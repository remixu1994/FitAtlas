import json
import re
import uuid
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sse_starlette.sse import EventSourceResponse
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from fitatlas.config import Settings
from fitatlas.database import get_session
from fitatlas.models import (
    Conversation,
    Document,
    DocumentStatus,
    IngestionJob,
    JobStatus,
    Message,
    Source,
)
from fitatlas.schemas import (
    ChatRequest,
    DocumentCreated,
    DocumentRead,
    JobRead,
    SearchRequest,
    SearchResponse,
)
from fitatlas.services.providers import OpenAICompatibleChatProvider
from fitatlas.services.text import needs_medical_notice, sha256_bytes

router = APIRouter()
ALLOWED_SUFFIXES = {".md", ".txt", ".pdf"}
SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")


def _services(request: Request):
    return request.app.state.retrieval, request.app.state.settings


async def _read_material(
    file: UploadFile | None,
    text_content: str | None,
    title: str,
    max_upload_mb: int,
) -> tuple[bytes, str, str]:
    if file is not None and text_content is not None:
        raise HTTPException(status_code=422, detail="上传文件和粘贴文本只能选择一种")

    if file is not None:
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in ALLOWED_SUFFIXES:
            raise HTTPException(status_code=415, detail="仅支持 .md、.txt 和 .pdf 文件")
        content = await file.read(max_upload_mb * 1024 * 1024 + 1)
        filename = file.filename or f"upload{suffix}"
        media_type = file.content_type or "application/octet-stream"
    elif text_content is not None:
        if not text_content.strip():
            raise HTTPException(status_code=422, detail="粘贴文本不能为空")
        content = text_content.encode("utf-8")
        filename = f"{title.strip()}.txt"
        media_type = "text/plain; charset=utf-8"
    else:
        raise HTTPException(status_code=422, detail="请选择素材文件或粘贴文本正文")

    if len(content) > max_upload_mb * 1024 * 1024:
        raise HTTPException(status_code=413, detail=f"素材不能超过 {max_upload_mb} MB")
    return content, filename, media_type


@router.get("/health/live")
async def live() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/health/ready")
async def ready(session: AsyncSession = Depends(get_session)) -> dict[str, str]:
    try:
        await session.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail="database unavailable") from exc
    return {"status": "ready"}


@router.get("/api/v1/documents", response_model=list[DocumentRead])
async def list_documents(session: AsyncSession = Depends(get_session)) -> list[DocumentRead]:
    stmt = select(Document).options(selectinload(Document.source)).order_by(Document.created_at.desc()).limit(100)
    documents = (await session.scalars(stmt)).all()
    return [DocumentRead(
        id=item.id, title=item.title, platform=item.source.platform,
        original_url=item.source.original_url, author=item.source.author,
        published_at=item.source.published_at, language=item.language, filename=item.filename,
        status=item.status.value, tags=item.tags, created_at=item.created_at,
    ) for item in documents]


@router.get("/api/v1/stats")
async def knowledge_stats(session: AsyncSession = Depends(get_session)) -> dict[str, int]:
    return {
        "documents": await session.scalar(select(func.count()).select_from(Document)) or 0,
        "published": await session.scalar(
            select(func.count()).select_from(Document).where(
                Document.status == DocumentStatus.published
            )
        ) or 0,
        "chunks": await session.scalar(
            select(func.count()).select_from(Document).join(Document.chunks)
        ) or 0,
    }


@router.post("/api/v1/documents", response_model=DocumentCreated, status_code=status.HTTP_202_ACCEPTED)
async def upload_document(
    request: Request,
    file: UploadFile | None = File(None),
    text_content: str | None = Form(None),
    title: str = Form(..., min_length=1, max_length=300),
    platform: str = Form(..., min_length=1, max_length=50),
    original_url: str | None = Form(None),
    author: str | None = Form(None),
    published_at: date | None = Form(None),
    language: str = Form("zh-CN"),
    tags: str = Form(""),
    copyright_note: str | None = Form(None),
    session: AsyncSession = Depends(get_session),
) -> DocumentCreated:
    settings: Settings = request.app.state.settings
    content, filename, media_type = await _read_material(
        file, text_content, title, settings.max_upload_mb
    )
    if original_url and urlsplit(original_url).scheme.lower() not in {"http", "https"}:
        raise HTTPException(status_code=422, detail="原始链接只支持 http 或 https")
    digest = sha256_bytes(content)
    duplicate = await session.scalar(select(Document).where(Document.sha256 == digest))
    if duplicate:
        raise HTTPException(status_code=409, detail=f"相同内容已存在：{duplicate.title}")

    document_id = uuid.uuid4()
    suffix = Path(filename).suffix.lower()
    safe_name = SAFE_FILENAME.sub("-", Path(filename).name).strip("-_")
    if not safe_name or safe_name.lower() in ALLOWED_SUFFIXES:
        safe_name = f"document{suffix}"
    relative_path = f"{document_id}/{safe_name or f'document{suffix}'}"
    destination = settings.upload_dir / relative_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    source = Source(
        platform=platform.strip(), original_url=original_url or None, author=author or None,
        published_at=published_at, copyright_note=copyright_note or None,
    )
    document = Document(
        id=document_id, source=source, title=title.strip(), language=language,
        filename=filename, media_type=media_type,
        storage_path=relative_path, sha256=digest,
        tags=[tag.strip() for tag in re.split(r"[,，]", tags) if tag.strip()],
        status=DocumentStatus.draft,
    )
    try:
        session.add_all([source, document])
        await session.flush()
        job = IngestionJob(document_id=document_id, status=JobStatus.queued, stage="queued")
        session.add(job)
        await session.commit()
    except Exception:
        await session.rollback()
        destination.unlink(missing_ok=True)
        try:
            destination.parent.rmdir()
        except OSError:
            pass
        raise
    return DocumentCreated(document_id=document.id, job_id=job.id)


@router.get("/api/v1/ingestion-jobs/{job_id}", response_model=JobRead)
async def get_job(job_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> JobRead:
    job = await session.get(IngestionJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return JobRead(
        id=job.id, document_id=job.document_id, status=job.status.value, stage=job.stage,
        error=job.error, attempts=job.attempts, created_at=job.created_at,
        started_at=job.started_at, finished_at=job.finished_at,
    )


@router.post("/api/v1/documents/{document_id}/reindex", response_model=DocumentCreated, status_code=202)
async def reindex_document(document_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> DocumentCreated:
    document = await session.get(Document, document_id)
    if not document:
        raise HTTPException(status_code=404, detail="文档不存在")
    active = await session.scalar(select(IngestionJob).where(
        IngestionJob.document_id == document_id,
        IngestionJob.status.in_([JobStatus.queued, JobStatus.running]),
    ))
    if active:
        return DocumentCreated(document_id=document_id, job_id=active.id, status=active.status.value)
    document.status = DocumentStatus.draft
    job = IngestionJob(document_id=document_id, status=JobStatus.queued, stage="queued")
    session.add(job)
    await session.commit()
    return DocumentCreated(document_id=document_id, job_id=job.id)


@router.post("/api/v1/reindex", status_code=202)
async def reindex_all_documents(session: AsyncSession = Depends(get_session)) -> dict[str, object]:
    active_document_ids = set((await session.scalars(select(IngestionJob.document_id).where(
        IngestionJob.status.in_([JobStatus.queued, JobStatus.running])
    ))).all())
    documents = (await session.scalars(select(Document).order_by(Document.created_at))).all()
    jobs: list[IngestionJob] = []
    for document in documents:
        if document.id in active_document_ids:
            continue
        document.status = DocumentStatus.draft
        job = IngestionJob(document_id=document.id, status=JobStatus.queued, stage="queued")
        session.add(job)
        jobs.append(job)
    await session.commit()
    return {"queued": len(jobs), "job_ids": [str(job.id) for job in jobs]}


@router.post("/api/v1/search", response_model=SearchResponse)
async def search_knowledge(
    request: Request, payload: SearchRequest, session: AsyncSession = Depends(get_session)
) -> SearchResponse:
    retrieval, _ = _services(request)
    return await retrieval.search(session, payload.query, payload.limit)


def _prompt(query: str, results: SearchResponse) -> list[dict[str, str]]:
    context = "\n\n".join(
        f"[{hit.citation.id}] {hit.citation.title}\n{hit.content}" for hit in results.results
    )
    return [
        {"role": "system", "content": (
            "你是 FitAtlas 健身知识助手。只能根据给定资料回答。每项事实必须用 [S1] 形式引用。"
            "资料不足或互相冲突时明确说明，不要猜测。不要将回答描述为医疗诊断。"
        )},
        {"role": "user", "content": f"问题：{query}\n\n可用资料：\n{context}"},
    ]


@router.post("/api/v1/chat")
async def chat(
    request: Request, payload: ChatRequest, session: AsyncSession = Depends(get_session)
) -> EventSourceResponse:
    retrieval, settings = _services(request)
    results = await retrieval.search(session, payload.query)
    conversation = await session.get(Conversation, payload.conversation_id) if payload.conversation_id else None
    if not conversation:
        conversation = Conversation(title=payload.query[:80])
        session.add(conversation)
        await session.flush()
    session.add(Message(conversation_id=conversation.id, role="user", content=payload.query, citations=[]))
    await session.commit()

    async def events() -> AsyncIterator[dict[str, str]]:
        citations = [hit.citation.model_dump(mode="json") for hit in results.results]
        yield {"event": "meta", "data": json.dumps({
            "conversation_id": str(conversation.id), "citations": citations,
            "medical_notice": needs_medical_notice(payload.query),
        }, ensure_ascii=False)}
        if not results.results:
            answer = "当前知识库中没有找到足够的相关资料，我不能据此给出可靠回答。"
            yield {"event": "token", "data": answer}
        elif not settings.llm_configured:
            answer = "尚未配置生成模型。以下是最相关的知识片段：\n\n" + "\n\n".join(
                f"[{hit.citation.id}] {hit.content}" for hit in results.results[:3]
            )
            yield {"event": "token", "data": answer}
        else:
            answer_parts: list[str] = []
            provider = OpenAICompatibleChatProvider(settings)
            try:
                async for token in provider.stream(_prompt(payload.query, results)):
                    answer_parts.append(token)
                    yield {"event": "token", "data": token}
                answer = "".join(answer_parts)
            except Exception as exc:
                yield {"event": "error", "data": json.dumps({"detail": str(exc)}, ensure_ascii=False)}
                return
        async with request.app.state.session_factory() as write_session:
            write_session.add(Message(
                conversation_id=conversation.id, role="assistant", content=answer, citations=citations
            ))
            await write_session.commit()
        yield {"event": "done", "data": "{}"}

    return EventSourceResponse(events())
