import asyncio
import logging
import uuid
from datetime import UTC, datetime

import anyio
from sqlalchemy import delete, select

from fitatlas.config import Settings
from fitatlas.database import SessionLocal
from fitatlas.models import Chunk, Document, DocumentStatus, IngestionJob, JobStatus
from fitatlas.services.providers import EmbeddingProvider
from fitatlas.services.text import CHUNK_VERSION, chunk_sections, extract_sections, tokenize_for_search

logger = logging.getLogger(__name__)


class IngestionWorker:
    def __init__(self, settings: Settings, embeddings: EmbeddingProvider) -> None:
        self.settings = settings
        self.embeddings = embeddings
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if not self.settings.background_worker or self._task:
            return
        async with SessionLocal() as session:
            jobs = (await session.scalars(select(IngestionJob).where(IngestionJob.status == JobStatus.running))).all()
            for job in jobs:
                job.status, job.stage, job.error = JobStatus.queued, "recovered", None
            await session.commit()
        self._task = asyncio.create_task(self._run(), name="fitatlas-ingestion-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task

    async def _run(self) -> None:
        while not self._stop.is_set():
            processed = await self.process_next()
            if not processed:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=1.0)
                except TimeoutError:
                    pass

    async def process_next(self) -> bool:
        async with SessionLocal() as session:
            async with session.begin():
                stmt = (
                    select(IngestionJob)
                    .where(IngestionJob.status == JobStatus.queued)
                    .order_by(IngestionJob.created_at)
                    .with_for_update(skip_locked=True)
                    .limit(1)
                )
                job = await session.scalar(stmt)
                if not job:
                    return False
                job.status, job.stage = JobStatus.running, "extracting"
                job.started_at, job.attempts = datetime.now(UTC), job.attempts + 1
                document = await session.get(Document, job.document_id)
                if document:
                    document.status = DocumentStatus.processing

        try:
            await self._process(job.id)
        except Exception as exc:
            logger.exception("Ingestion job %s failed", job.id)
            async with SessionLocal() as session:
                failed_job = await session.get(IngestionJob, job.id)
                document = await session.get(Document, failed_job.document_id) if failed_job else None
                if failed_job:
                    failed_job.status, failed_job.stage = JobStatus.failed, "failed"
                    failed_job.error, failed_job.finished_at = str(exc)[:4000], datetime.now(UTC)
                if document:
                    document.status = DocumentStatus.failed
                await session.commit()
        return True

    async def _process(self, job_id: uuid.UUID) -> None:
        async with SessionLocal() as session:
            job = await session.get(IngestionJob, job_id)
            document = await session.get(Document, job.document_id)
            if not document:
                raise ValueError("文档不存在")
            sections = await anyio.to_thread.run_sync(
                extract_sections, self.settings.upload_dir / document.storage_path, document.media_type
            )
            extracted_text = "\n\n".join(section.text for section in sections)
            job.stage = "chunking"
            document.extracted_text = extracted_text
            await session.commit()

            chunks = chunk_sections(sections, self.settings.chunk_tokens, self.settings.chunk_overlap_tokens)
            if not chunks:
                raise ValueError("没有生成任何有效文本块")
            job.stage = "embedding"
            await session.commit()
            vectors = await self.embeddings.embed([chunk.content for chunk in chunks])

            job.stage = "indexing"
            await session.execute(delete(Chunk).where(Chunk.document_id == document.id))
            for ordinal, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
                search_text = tokenize_for_search(
                    " ".join([document.title, *document.tags, *chunk.heading_path, chunk.content])
                )
                session.add(Chunk(
                    document_id=document.id, ordinal=ordinal, content=chunk.content,
                    heading_path=chunk.heading_path, page_number=chunk.page_number,
                    start_time=chunk.start_time, end_time=chunk.end_time,
                    token_count=chunk.token_count, embedding=vector, search_text=search_text,
                ))
            document.status = DocumentStatus.published
            document.embedding_model = self.embeddings.model_name
            document.chunk_version = CHUNK_VERSION
            job.status, job.stage, job.error = JobStatus.succeeded, "published", None
            job.finished_at = datetime.now(UTC)
            await session.commit()
