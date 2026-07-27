import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.mark.asyncio
async def test_pgvector_extension_and_schema_are_ready() -> None:
    database_url = os.getenv("FITATLAS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set FITATLAS_TEST_DATABASE_URL to run PostgreSQL integration tests")
    engine = create_async_engine(database_url)
    async with engine.connect() as connection:
        extension = await connection.scalar(
            text("SELECT extname FROM pg_extension WHERE extname='vector'")
        )
        tables = set(
            (
                await connection.execute(
                    text("SELECT tablename FROM pg_tables WHERE schemaname='public'")
                )
            ).scalars()
        )
    await engine.dispose()
    assert extension == "vector"
    assert {
        "sources",
        "documents",
        "chunks",
        "ingestion_jobs",
        "ingestion_requests",
    }.issubset(tables)


@pytest.mark.asyncio
async def test_ai_ingestion_schema_is_ready() -> None:
    database_url = os.getenv("FITATLAS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set FITATLAS_TEST_DATABASE_URL to run PostgreSQL integration tests")
    engine = create_async_engine(database_url)
    async with engine.connect() as connection:
        document_columns = set(
            (
                await connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name='documents'"
                    )
                )
            ).scalars()
        )
        request_columns = set(
            (
                await connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name='ingestion_requests'"
                    )
                )
            ).scalars()
        )
    await engine.dispose()
    assert {
        "external_system",
        "external_id",
        "content_format",
        "producer",
        "provenance",
    }.issubset(document_columns)
    assert {
        "idempotency_key",
        "request_hash",
        "document_id",
        "job_id",
        "response_status",
        "response_body",
    }.issubset(request_columns)


@pytest.mark.asyncio
async def test_deleting_document_cascades_chunks_but_keeps_source() -> None:
    database_url = os.getenv("FITATLAS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set FITATLAS_TEST_DATABASE_URL to run PostgreSQL integration tests")
    engine = create_async_engine(database_url)
    source_id, document_id, chunk_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    vector = "[" + ",".join(["0"] * 1024) + "]"
    async with engine.connect() as connection:
        transaction = await connection.begin()
        try:
            await connection.execute(
                text("INSERT INTO sources(id, platform) VALUES (:source_id, 'test')"),
                {"source_id": source_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO documents(id, source_id, title, language, filename, media_type, "
                    "storage_path, sha256, status, tags) VALUES (:document_id, :source_id, "
                    "'test', 'zh-CN', 'test.txt', 'text/plain', 'test/test.txt', :sha256, "
                    "'published', '[]')"
                ),
                {
                    "document_id": document_id,
                    "source_id": source_id,
                    "sha256": uuid.uuid4().hex * 2,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO chunks(id, document_id, ordinal, content, heading_path, "
                    "token_count, embedding, search_text) VALUES (:chunk_id, :document_id, "
                    "0, 'test', '[]', 1, CAST(:vector AS vector), 'test')"
                ),
                {"chunk_id": chunk_id, "document_id": document_id, "vector": vector},
            )
            await connection.execute(
                text("DELETE FROM documents WHERE id=:id"), {"id": document_id}
            )
            remaining_chunks = await connection.scalar(
                text("SELECT count(*) FROM chunks WHERE id=:id"), {"id": chunk_id}
            )
            remaining_sources = await connection.scalar(
                text("SELECT count(*) FROM sources WHERE id=:id"), {"id": source_id}
            )
            assert remaining_chunks == 0
            assert remaining_sources == 1
        finally:
            await transaction.rollback()
    await engine.dispose()
