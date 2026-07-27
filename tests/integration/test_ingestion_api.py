import json
import os

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from fitatlas.config import Settings
from fitatlas.database import get_session
from fitatlas.main import app
from fitatlas.models import (
    Document,
    DocumentStatus,
    IngestionJob,
    IngestionRequest,
    JobStatus,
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
