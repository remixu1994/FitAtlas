import asyncio
import json
import os

import httpx
import pytest
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from fitatlas.config import Settings
from fitatlas.database import get_session
from fitatlas.main import app
from fitatlas.models import (
    Document,
    DocumentStatus,
    IngestionJob,
    IngestionRequest,
    JobStatus,
    Source,
)


def _metadata(external_id: str) -> dict:
    return {
        "schema_version": "1.0",
        "external_system": "fitatlas-integration-tests",
        "external_id": external_id,
        "producer": {
            "name": "pytest",
            "version": "1.0.0",
            "model": "integration-test",
        },
        "source": {
            "platform": "integration-test",
            "original_url": "https://example.com/fitness/bench-press",
            "author": "测试作者",
        },
        "document": {
            "title": "卧推技术集成测试",
            "language": "zh-CN",
            "tags": ["卧推", "胸部"],
        },
        "provenance": {
            "transformation": "ai_normalized",
            "notes": "事务回滚的 API 集成测试",
        },
    }


@pytest.mark.asyncio
async def test_markdown_ingestion_creates_job_and_replays_idempotently(tmp_path) -> None:
    database_url = os.getenv("FITATLAS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set FITATLAS_TEST_DATABASE_URL to run PostgreSQL integration tests")

    engine = create_async_engine(database_url)
    async with engine.connect() as connection:
        transaction = await connection.begin()

        async def override_session():
            async with AsyncSession(
                bind=connection,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            ) as session:
                yield session

        previous_settings = getattr(app.state, "settings", None)
        app.state.settings = Settings(
            database_url=database_url,
            upload_dir=tmp_path,
            ingestion_api_key="integration-test-key",
            background_worker=False,
        )
        app.dependency_overrides[get_session] = override_session
        external_id = f"markdown-{os.urandom(8).hex()}"
        idempotency_key = f"integration-{os.urandom(8).hex()}"
        request_files = {
            "file": (
                "bench-press.md",
                "# 卧推技术\n\n肩胛后缩下沉，保持上背稳定。",
                "text/markdown",
            )
        }
        request_data = {"metadata": json.dumps(_metadata(external_id), ensure_ascii=False)}
        request_headers = {
            "Authorization": "Bearer integration-test-key",
            "Idempotency-Key": idempotency_key,
        }

        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(
                transport=transport,
                base_url="http://testserver",
            ) as client:
                created = await client.post(
                    "/api/v1/ingestions",
                    files=request_files,
                    data=request_data,
                    headers=request_headers,
                )
                replay = await client.post(
                    "/api/v1/ingestions",
                    files=request_files,
                    data=request_data,
                    headers=request_headers,
                )
                idempotency_conflict = await client.post(
                    "/api/v1/ingestions",
                    files={
                        "file": (
                            "bench-press.md",
                            "# 卧推技术\n\n这不是原请求的内容。",
                            "text/markdown",
                        )
                    },
                    data=request_data,
                    headers=request_headers,
                )

            assert created.status_code == 202
            assert created.json()["operation"] == "created"
            assert created.json()["status"] == "queued"
            assert created.json()["status_url"].startswith("/api/v1/ingestion-jobs/")
            assert replay.status_code == created.status_code
            assert replay.json() == created.json()
            assert idempotency_conflict.status_code == 409
            assert idempotency_conflict.json()["detail"]["code"] == "IDEMPOTENCY_CONFLICT"

            async with AsyncSession(
                bind=connection,
                expire_on_commit=False,
                join_transaction_mode="create_savepoint",
            ) as verification:
                assert (
                    await verification.scalar(
                        select(func.count(Document.id)).where(
                            Document.external_system == "fitatlas-integration-tests",
                            Document.external_id == external_id,
                        )
                    )
                    == 1
                )
                document = await verification.get(Document, created.json()["document_id"])
                job = await verification.get(IngestionJob, created.json()["job_id"])
                assert document is not None
                assert job is not None
                document.status = DocumentStatus.published
                job.status = JobStatus.succeeded
                job.stage = "published"
                await verification.commit()

            unchanged_headers = {
                **request_headers,
                "Idempotency-Key": f"integration-unchanged-{os.urandom(8).hex()}",
            }
            update_headers = {
                **request_headers,
                "Idempotency-Key": f"integration-update-{os.urandom(8).hex()}",
            }
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://testserver",
            ) as client:
                unchanged = await client.post(
                    "/api/v1/ingestions",
                    files=request_files,
                    data=request_data,
                    headers=unchanged_headers,
                )
                updated = await client.post(
                    "/api/v1/ingestions",
                    files={
                        "file": (
                            "bench-press.md",
                            "# 卧推技术\n\n肩胛稳定，并根据个体情况控制训练负荷。",
                            "text/markdown",
                        )
                    },
                    data=request_data,
                    headers=update_headers,
                )

            assert unchanged.status_code == 200
            assert unchanged.json()["operation"] == "unchanged"
            assert unchanged.json()["job_id"] is None
            assert updated.status_code == 202
            assert updated.json()["operation"] == "updated"
            assert updated.json()["document_id"] == created.json()["document_id"]

            async with AsyncSession(bind=connection, expire_on_commit=False) as verification:
                assert (
                    await verification.scalar(
                        select(func.count(IngestionJob.id)).where(
                            IngestionJob.document_id == created.json()["document_id"]
                        )
                    )
                    == 2
                )
                assert (
                    await verification.scalar(
                        select(func.count(IngestionRequest.id)).where(
                            IngestionRequest.document_id == created.json()["document_id"]
                        )
                    )
                    == 3
                )
        finally:
            app.dependency_overrides.pop(get_session, None)
            if previous_settings is None:
                del app.state.settings
            else:
                app.state.settings = previous_settings
            await transaction.rollback()
    await engine.dispose()


@pytest.mark.asyncio
async def test_concurrent_updates_are_serialized_and_keep_winner_file(tmp_path) -> None:
    database_url = os.getenv("FITATLAS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set FITATLAS_TEST_DATABASE_URL to run PostgreSQL integration tests")

    engine = create_async_engine(database_url)
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def override_session():
        async with sessions() as session:
            yield session

    previous_settings = getattr(app.state, "settings", None)
    app.state.settings = Settings(
        database_url=database_url,
        upload_dir=tmp_path,
        ingestion_api_key="integration-test-key",
        background_worker=False,
    )
    app.dependency_overrides[get_session] = override_session
    external_id = f"concurrency-{os.urandom(8).hex()}"
    request_data = {"metadata": json.dumps(_metadata(external_id), ensure_ascii=False)}
    auth_header = {"Authorization": "Bearer integration-test-key"}
    document_id = None
    source_id = None

    async def post_markdown(
        client: httpx.AsyncClient,
        *,
        key: str,
        content: str,
    ) -> httpx.Response:
        return await client.post(
            "/api/v1/ingestions",
            files={"file": ("bench-press.md", content, "text/markdown")},
            data=request_data,
            headers={**auth_header, "Idempotency-Key": key},
        )

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            created = await post_markdown(
                client,
                key=f"create-{os.urandom(8).hex()}",
                content="# 初始版本\n\n卧推动作要领。",
            )
            assert created.status_code == 202
            document_id = created.json()["document_id"]

            page = await client.get("/api/v1/documents?offset=0&limit=1")
            assert page.status_code == 200
            assert len(page.json()["items"]) == 1
            assert page.json()["total"] >= 1
            assert page.json()["limit"] == 1

            async with sessions() as session:
                document = await session.get(Document, document_id)
                job = await session.get(IngestionJob, created.json()["job_id"])
                assert document is not None
                assert job is not None
                source_id = document.source_id
                initial_path = tmp_path / document.storage_path
                document.status = DocumentStatus.published
                job.status = JobStatus.succeeded
                job.stage = "published"
                await session.commit()

            shared_key = f"shared-{os.urandom(8).hex()}"
            same_results = await asyncio.gather(
                post_markdown(
                    client,
                    key=shared_key,
                    content="# 第二版本\n\n保持肩胛稳定。",
                ),
                post_markdown(
                    client,
                    key=shared_key,
                    content="# 第二版本\n\n保持肩胛稳定。",
                ),
            )
            assert [result.status_code for result in same_results] == [202, 202]
            assert same_results[0].json() == same_results[1].json()

            async with sessions() as session:
                document = await session.get(Document, document_id)
                job = await session.get(
                    IngestionJob,
                    same_results[0].json()["job_id"],
                )
                assert document is not None
                assert job is not None
                second_path = tmp_path / document.storage_path
                assert second_path.exists()
                assert not initial_path.exists()
                document.status = DocumentStatus.published
                job.status = JobStatus.succeeded
                job.stage = "published"
                await session.commit()

            competing_results = await asyncio.gather(
                post_markdown(
                    client,
                    key=f"competing-a-{os.urandom(8).hex()}",
                    content="# 第三版本 A\n\n控制训练负荷。",
                ),
                post_markdown(
                    client,
                    key=f"competing-b-{os.urandom(8).hex()}",
                    content="# 第三版本 B\n\n控制动作节奏。",
                ),
            )
            assert sorted(result.status_code for result in competing_results) == [202, 409]
            conflict = next(result for result in competing_results if result.status_code == 409)
            assert conflict.json()["detail"]["code"] == "INGESTION_IN_PROGRESS"

            async with sessions() as session:
                document = await session.get(Document, document_id)
                assert document is not None
                assert (tmp_path / document.storage_path).exists()
                assert not second_path.exists()
                active_jobs = await session.scalar(
                    select(func.count(IngestionJob.id)).where(
                        IngestionJob.document_id == document.id,
                        IngestionJob.status == JobStatus.queued,
                    )
                )
                assert active_jobs == 1
    finally:
        app.dependency_overrides.pop(get_session, None)
        if previous_settings is None:
            del app.state.settings
        else:
            app.state.settings = previous_settings
        if document_id:
            async with sessions() as session:
                await session.execute(
                    delete(IngestionRequest).where(IngestionRequest.document_id == document_id)
                )
                document = await session.get(Document, document_id)
                if document:
                    await session.delete(document)
                await session.commit()
                if source_id:
                    await session.execute(delete(Source).where(Source.id == source_id))
                    await session.commit()
        await engine.dispose()
