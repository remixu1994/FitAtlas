import json
import logging
import re
import secrets
import uuid
from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sse_starlette.sse import EventSourceResponse

from fitatlas.config import Settings
from fitatlas.database import get_session
from fitatlas.models import (
    Conversation,
    Document,
    DocumentStatus,
    IngestionJob,
    IngestionRequest,
    JobStatus,
    Message,
    Source,
)
from fitatlas.schemas import (
    ChatRequest,
    DocumentCreated,
    DocumentPage,
    DocumentRead,
    IngestionMetadata,
    IngestionResponse,
    JobRead,
    SearchRequest,
    SearchResponse,
)
from fitatlas.services.providers import OpenAICompatibleChatProvider
from fitatlas.services.text import needs_medical_notice, sha256_bytes

router = APIRouter()
logger = logging.getLogger(__name__)
ALLOWED_SUFFIXES = {".md", ".txt", ".pdf"}
SAFE_FILENAME = re.compile(r"[^A-Za-z0-9._-]+")
IDEMPOTENCY_KEY = re.compile(r"^[A-Za-z0-9._:-]+$")
MAX_FILENAME_BYTES = 180
ingestion_bearer = HTTPBearer(auto_error=False, scheme_name="IngestionApiKey")


def _services(request: Request):
    return request.app.state.retrieval, request.app.state.settings


def _ingestion_error(status_code: int, code: str, detail: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "detail": detail},
    )


def _safe_upload_filename(filename: str, fallback_stem: str = "document") -> str:
    suffix = Path(filename).suffix.lower()
    sanitized = SAFE_FILENAME.sub("-", Path(filename).name).strip("-_")
    if not sanitized or sanitized.lower() == suffix:
        sanitized = f"{fallback_stem}{suffix}"
    sanitized_suffix = Path(sanitized).suffix.lower()
    stem = Path(sanitized).stem.strip("._-") or fallback_stem
    byte_budget = max(1, MAX_FILENAME_BYTES - len(sanitized_suffix.encode("utf-8")))
    stem_bytes = stem.encode("utf-8")[:byte_budget]
    while stem_bytes:
        try:
            stem = stem_bytes.decode("utf-8")
            break
        except UnicodeDecodeError:
            stem_bytes = stem_bytes[:-1]
    return f"{stem or fallback_stem}{sanitized_suffix}"


def _required_text(value: str, label: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise HTTPException(status_code=422, detail=f"{label}不能为空")
    return normalized


def _delete_upload(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not delete superseded upload %s", path, exc_info=True)


async def _idempotent_replay(
    session: AsyncSession,
    response: Response,
    idempotency_key: str,
    request_hash: str,
) -> IngestionResponse | None:
    replay = await session.scalar(
        select(IngestionRequest).where(IngestionRequest.idempotency_key == idempotency_key)
    )
    if not replay:
        return None
    if replay.request_hash != request_hash:
        raise _ingestion_error(
            409,
            "IDEMPOTENCY_CONFLICT",
            "相同 Idempotency-Key 已用于不同的请求内容",
        )
    response.status_code = replay.response_status
    return IngestionResponse.model_validate(replay.response_body)


async def require_ingestion_api_key(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(ingestion_bearer),
) -> None:
    settings: Settings = request.app.state.settings
    if not settings.ingestion_api_key:
        raise _ingestion_error(
            503,
            "INGESTION_API_NOT_CONFIGURED",
            "服务端尚未配置 FITATLAS_INGESTION_API_KEY",
        )
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not secrets.compare_digest(credentials.credentials, settings.ingestion_api_key)
    ):
        raise HTTPException(
            status_code=401,
            detail={"code": "UNAUTHORIZED", "detail": "无效的 Ingestion API Key"},
            headers={"WWW-Authenticate": "Bearer"},
        )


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


def _parse_ingestion_metadata(raw: str) -> IngestionMetadata:
    try:
        return IngestionMetadata.model_validate_json(raw)
    except ValidationError as exc:
        errors = [
            {
                "field": ".".join(str(item) for item in error["loc"]),
                "message": error["msg"],
                "type": error["type"],
            }
            for error in exc.errors()
        ]
        raise HTTPException(
            status_code=422,
            detail={
                "code": "VALIDATION_ERROR",
                "detail": "metadata JSON 不符合接口契约",
                "errors": errors,
            },
        ) from exc


def _ingestion_response(
    *,
    request_id: uuid.UUID,
    document_id: uuid.UUID,
    job_id: uuid.UUID | None,
    operation: str,
    current_status: str,
    digest: str,
) -> IngestionResponse:
    return IngestionResponse(
        request_id=request_id,
        document_id=document_id,
        job_id=job_id,
        operation=operation,
        status=current_status,
        content_sha256=digest,
        status_url=f"/api/v1/ingestion-jobs/{job_id}" if job_id else None,
    )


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


@router.get("/api/v1/documents", response_model=DocumentPage)
async def list_documents(
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
) -> DocumentPage:
    total = await session.scalar(select(func.count()).select_from(Document)) or 0
    stmt = (
        select(Document)
        .options(selectinload(Document.source))
        .order_by(Document.created_at.desc())
        .offset(offset)
        .limit(limit)
    )
    documents = (await session.scalars(stmt)).all()
    items = [
        DocumentRead(
            id=item.id,
            title=item.title,
            platform=item.source.platform,
            original_url=item.source.original_url,
            author=item.source.author,
            published_at=item.source.published_at,
            language=item.language,
            filename=item.filename,
            status=item.status.value,
            tags=item.tags,
            created_at=item.created_at,
        )
        for item in documents
    ]
    return DocumentPage(items=items, total=total, limit=limit, offset=offset)


@router.get("/api/v1/stats")
async def knowledge_stats(session: AsyncSession = Depends(get_session)) -> dict[str, int]:
    return {
        "documents": await session.scalar(select(func.count()).select_from(Document)) or 0,
        "published": await session.scalar(
            select(func.count())
            .select_from(Document)
            .where(Document.status == DocumentStatus.published)
        )
        or 0,
        "chunks": await session.scalar(
            select(func.count()).select_from(Document).join(Document.chunks)
        )
        or 0,
    }


@router.post(
    "/api/v1/documents", response_model=DocumentCreated, status_code=status.HTTP_202_ACCEPTED
)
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
    title = _required_text(title, "标题")
    platform = _required_text(platform, "来源平台")
    language = _required_text(language, "语言")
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
    safe_name = _safe_upload_filename(filename, "document")
    relative_path = f"{document_id}/{safe_name}"
    destination = settings.upload_dir / relative_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    source = Source(
        platform=platform,
        original_url=original_url or None,
        author=author or None,
        published_at=published_at,
        copyright_note=copyright_note or None,
    )
    document = Document(
        id=document_id,
        source=source,
        title=title,
        language=language,
        filename=safe_name,
        media_type=media_type,
        storage_path=relative_path,
        sha256=digest,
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


@router.post(
    "/api/v1/ingestions",
    response_model=IngestionResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="AI Markdown 素材入库",
    description=(
        "接收一个 Markdown 文件和序列化为 JSON 字符串的 metadata part。"
        "接口通过 external_system/external_id 识别外部文档，通过 Idempotency-Key "
        "保证网络重试安全，并异步创建入库任务。"
    ),
    responses={
        200: {"description": "外部文档内容未变化，没有创建新任务"},
        401: {"description": "Bearer API Key 无效"},
        409: {"description": "幂等冲突、活动任务冲突或内容重复"},
        413: {"description": "Markdown 文件超过大小限制"},
        415: {"description": "文件不是 .md"},
        422: {"description": "metadata 或 Markdown 内容不合法"},
        503: {"description": "服务端未配置 Ingestion API Key"},
    },
)
async def ingest_ai_markdown(
    request: Request,
    response: Response,
    file: UploadFile = File(..., description="UTF-8 Markdown 文件"),
    metadata_json: str = Form(
        ...,
        alias="metadata",
        description="符合 IngestionMetadata schema 的 JSON 字符串",
    ),
    idempotency_key: str = Header(
        ...,
        alias="Idempotency-Key",
        min_length=1,
        max_length=200,
    ),
    _: None = Depends(require_ingestion_api_key),
    session: AsyncSession = Depends(get_session),
) -> IngestionResponse:
    settings: Settings = request.app.state.settings
    if not IDEMPOTENCY_KEY.fullmatch(idempotency_key):
        raise _ingestion_error(
            422,
            "INVALID_IDEMPOTENCY_KEY",
            "Idempotency-Key 只允许字母、数字、点、下划线、冒号和横线",
        )

    metadata = _parse_ingestion_metadata(metadata_json)
    if metadata.source.original_url and urlsplit(
        metadata.source.original_url
    ).scheme.lower() not in {"http", "https"}:
        raise _ingestion_error(
            422,
            "INVALID_SOURCE_URL",
            "source.original_url 只支持 http 或 https",
        )
    if metadata.source.published_at and metadata.source.published_at > date.today():
        raise _ingestion_error(
            422,
            "INVALID_PUBLISHED_AT",
            "source.published_at 不能晚于今天",
        )

    suffix = Path(file.filename or "").suffix.lower()
    if suffix != ".md":
        raise _ingestion_error(415, "UNSUPPORTED_MEDIA_TYPE", "AI 入库接口只支持 .md 文件")
    content = await file.read(settings.max_upload_mb * 1024 * 1024 + 1)
    if len(content) > settings.max_upload_mb * 1024 * 1024:
        raise _ingestion_error(
            413,
            "CONTENT_TOO_LARGE",
            f"Markdown 文件不能超过 {settings.max_upload_mb} MB",
        )
    try:
        decoded = content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise _ingestion_error(
            422,
            "INVALID_MARKDOWN_ENCODING",
            "Markdown 文件必须使用 UTF-8 编码",
        ) from exc
    if not decoded.strip():
        raise _ingestion_error(422, "EMPTY_CONTENT", "Markdown 文件内容不能为空")

    digest = sha256_bytes(content)
    canonical_metadata = json.dumps(
        metadata.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    request_hash = sha256_bytes(content + b"\0" + canonical_metadata)

    replay = await _idempotent_replay(session, response, idempotency_key, request_hash)
    if replay:
        return replay

    existing = await session.scalar(
        select(Document)
        .where(
            Document.external_system == metadata.external_system,
            Document.external_id == metadata.external_id,
        )
        .options(selectinload(Document.source))
        .with_for_update()
    )
    replay = await _idempotent_replay(session, response, idempotency_key, request_hash)
    if replay:
        return replay
    active_job = None
    if existing:
        active_job = await session.scalar(
            select(IngestionJob)
            .where(
                IngestionJob.document_id == existing.id,
                IngestionJob.status.in_([JobStatus.queued, JobStatus.running]),
            )
            .order_by(IngestionJob.created_at.desc())
        )

    request_id = uuid.uuid4()
    if existing and existing.sha256 == digest:
        status_code = 202 if active_job else 200
        result = _ingestion_response(
            request_id=request_id,
            document_id=existing.id,
            job_id=active_job.id if active_job else None,
            operation="unchanged",
            current_status=active_job.status.value if active_job else existing.status.value,
            digest=digest,
        )
        session.add(
            IngestionRequest(
                id=request_id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                document_id=existing.id,
                job_id=active_job.id if active_job else None,
                response_status=status_code,
                response_body=result.model_dump(mode="json"),
            )
        )
        try:
            await session.commit()
        except IntegrityError as exc:
            await session.rollback()
            replay = await _idempotent_replay(session, response, idempotency_key, request_hash)
            if replay:
                return replay
            raise _ingestion_error(
                409,
                "INGESTION_CONFLICT",
                "外部文档标识或 Idempotency-Key 已存在",
            ) from exc
        response.status_code = status_code
        return result

    if existing and active_job:
        raise _ingestion_error(
            409,
            "INGESTION_IN_PROGRESS",
            f"该外部文档已有活动任务：{active_job.id}",
        )

    duplicate = await session.scalar(select(Document).where(Document.sha256 == digest))
    if duplicate and (not existing or duplicate.id != existing.id):
        raise _ingestion_error(
            409,
            "CONTENT_DUPLICATE",
            f"相同 Markdown 内容已属于文档：{duplicate.id}",
        )

    document_id = existing.id if existing else uuid.uuid4()
    request_id = uuid.uuid4()
    safe_name = _safe_upload_filename(file.filename or ".md", f"document-{digest[:12]}")
    relative_path = f"{document_id}/{digest[:16]}-{request_id.hex[:12]}-{safe_name}"
    destination = settings.upload_dir / relative_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content)
    previous_storage_path = existing.storage_path if existing else None

    try:
        if existing:
            source = existing.source
            source.platform = metadata.source.platform
            source.original_url = metadata.source.original_url
            source.author = metadata.source.author
            source.published_at = metadata.source.published_at
            source.copyright_note = metadata.source.copyright_note

            document = existing
            document.title = metadata.document.title
            document.language = metadata.document.language
            document.filename = safe_name
            document.media_type = "text/markdown"
            document.storage_path = relative_path
            document.sha256 = digest
            document.tags = metadata.document.tags
            document.external_system = metadata.external_system
            document.external_id = metadata.external_id
            document.content_format = "markdown"
            document.producer = metadata.producer.model_dump(mode="json", exclude_none=True)
            document.provenance = metadata.provenance.model_dump(mode="json", exclude_none=True)
            document.status = DocumentStatus.draft
            operation = "updated"
        else:
            source = Source(
                platform=metadata.source.platform,
                original_url=metadata.source.original_url,
                author=metadata.source.author,
                published_at=metadata.source.published_at,
                copyright_note=metadata.source.copyright_note,
            )
            document = Document(
                id=document_id,
                source=source,
                title=metadata.document.title,
                language=metadata.document.language,
                filename=safe_name,
                media_type="text/markdown",
                storage_path=relative_path,
                sha256=digest,
                tags=metadata.document.tags,
                external_system=metadata.external_system,
                external_id=metadata.external_id,
                content_format="markdown",
                producer=metadata.producer.model_dump(mode="json", exclude_none=True),
                provenance=metadata.provenance.model_dump(mode="json", exclude_none=True),
                status=DocumentStatus.draft,
            )
            session.add_all([source, document])
            operation = "created"

        await session.flush()
        job = IngestionJob(
            document_id=document.id,
            status=JobStatus.queued,
            stage="queued",
        )
        session.add(job)
        await session.flush()

        result = _ingestion_response(
            request_id=request_id,
            document_id=document.id,
            job_id=job.id,
            operation=operation,
            current_status="queued",
            digest=digest,
        )
        session.add(
            IngestionRequest(
                id=request_id,
                idempotency_key=idempotency_key,
                request_hash=request_hash,
                document_id=document.id,
                job_id=job.id,
                response_status=202,
                response_body=result.model_dump(mode="json"),
            )
        )
        await session.commit()
        if previous_storage_path and previous_storage_path != relative_path:
            _delete_upload(settings.upload_dir / previous_storage_path)
        return result
    except IntegrityError as exc:
        await session.rollback()
        _delete_upload(destination)
        replay = await _idempotent_replay(session, response, idempotency_key, request_hash)
        if replay:
            return replay
        raise _ingestion_error(
            409,
            "INGESTION_CONFLICT",
            "外部文档标识或 Idempotency-Key 已存在",
        ) from exc
    except Exception:
        await session.rollback()
        _delete_upload(destination)
        raise


@router.get("/api/v1/ingestion-jobs/{job_id}", response_model=JobRead)
async def get_job(job_id: uuid.UUID, session: AsyncSession = Depends(get_session)) -> JobRead:
    job = await session.get(IngestionJob, job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return JobRead(
        id=job.id,
        document_id=job.document_id,
        status=job.status.value,
        stage=job.stage,
        error=job.error,
        attempts=job.attempts,
        created_at=job.created_at,
        started_at=job.started_at,
        finished_at=job.finished_at,
    )


@router.post(
    "/api/v1/documents/{document_id}/reindex", response_model=DocumentCreated, status_code=202
)
async def reindex_document(
    document_id: uuid.UUID, session: AsyncSession = Depends(get_session)
) -> DocumentCreated:
    document = await session.get(Document, document_id)
    if not document:
        raise HTTPException(status_code=404, detail="文档不存在")
    active = await session.scalar(
        select(IngestionJob).where(
            IngestionJob.document_id == document_id,
            IngestionJob.status.in_([JobStatus.queued, JobStatus.running]),
        )
    )
    if active:
        return DocumentCreated(
            document_id=document_id, job_id=active.id, status=active.status.value
        )
    document.status = DocumentStatus.draft
    job = IngestionJob(document_id=document_id, status=JobStatus.queued, stage="queued")
    session.add(job)
    await session.commit()
    return DocumentCreated(document_id=document_id, job_id=job.id)


@router.post("/api/v1/reindex", status_code=202)
async def reindex_all_documents(session: AsyncSession = Depends(get_session)) -> dict[str, object]:
    active_document_ids = set(
        (
            await session.scalars(
                select(IngestionJob.document_id).where(
                    IngestionJob.status.in_([JobStatus.queued, JobStatus.running])
                )
            )
        ).all()
    )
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
        {
            "role": "system",
            "content": (
                "你是 FitAtlas 健身知识助手。只能根据给定资料回答。每项事实必须用 [S1] 形式引用。"
                "资料不足或互相冲突时明确说明，不要猜测。不要将回答描述为医疗诊断。"
            ),
        },
        {"role": "user", "content": f"问题：{query}\n\n可用资料：\n{context}"},
    ]


@router.post("/api/v1/chat")
async def chat(
    request: Request, payload: ChatRequest, session: AsyncSession = Depends(get_session)
) -> EventSourceResponse:
    retrieval, settings = _services(request)
    results = await retrieval.search(session, payload.query)
    conversation = (
        await session.get(Conversation, payload.conversation_id)
        if payload.conversation_id
        else None
    )
    if not conversation:
        conversation = Conversation(title=payload.query[:80])
        session.add(conversation)
        await session.flush()
    session.add(
        Message(conversation_id=conversation.id, role="user", content=payload.query, citations=[])
    )
    await session.commit()

    async def events() -> AsyncIterator[dict[str, str]]:
        citations = [hit.citation.model_dump(mode="json") for hit in results.results]
        yield {
            "event": "meta",
            "data": json.dumps(
                {
                    "conversation_id": str(conversation.id),
                    "citations": citations,
                    "medical_notice": needs_medical_notice(payload.query),
                },
                ensure_ascii=False,
            ),
        }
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
                yield {
                    "event": "error",
                    "data": json.dumps({"detail": str(exc)}, ensure_ascii=False),
                }
                return
        async with request.app.state.session_factory() as write_session:
            write_session.add(
                Message(
                    conversation_id=conversation.id,
                    role="assistant",
                    content=answer,
                    citations=citations,
                )
            )
            await write_session.commit()
        yield {"event": "done", "data": "{}"}

    return EventSourceResponse(events())
