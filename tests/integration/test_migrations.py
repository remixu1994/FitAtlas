import asyncio
import os
import sys
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.mark.asyncio
async def test_full_migration_chain_on_fresh_database() -> None:
    database_url = os.getenv("FITATLAS_TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("Set FITATLAS_TEST_DATABASE_URL to run PostgreSQL integration tests")

    database_name = f"fitatlas_migration_test_{uuid.uuid4().hex[:12]}"
    assert database_name.startswith("fitatlas_migration_test_")
    parsed_url = make_url(database_url)
    admin_url = parsed_url.set(database="postgres")
    temporary_url = parsed_url.set(database=database_name)
    admin_engine = create_async_engine(admin_url, isolation_level="AUTOCOMMIT")

    try:
        async with admin_engine.connect() as connection:
            try:
                await connection.execute(text(f'CREATE DATABASE "{database_name}"'))
            except DBAPIError as exc:
                pytest.skip(f"Database user cannot create temporary databases: {exc}")

        environment = os.environ.copy()
        environment["FITATLAS_DATABASE_URL"] = temporary_url.render_as_string(hide_password=False)
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "alembic",
            "upgrade",
            "head",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=environment,
        )
        output, _ = await process.communicate()
        assert process.returncode == 0, output.decode("utf-8", errors="replace")

        temporary_engine = create_async_engine(temporary_url)
        try:
            async with temporary_engine.connect() as connection:
                revision = await connection.scalar(text("SELECT version_num FROM alembic_version"))
                tables = set(
                    (
                        await connection.execute(
                            text("SELECT tablename FROM pg_tables WHERE schemaname='public'")
                        )
                    ).scalars()
                )
            assert revision == "0002_ai_ingestion_api"
            assert {
                "documents",
                "chunks",
                "ingestion_jobs",
                "ingestion_requests",
            }.issubset(tables)
        finally:
            await temporary_engine.dispose()
    finally:
        async with admin_engine.connect() as connection:
            exists = await connection.scalar(
                text("SELECT 1 FROM pg_database WHERE datname=:name"),
                {"name": database_name},
            )
            if exists:
                await connection.execute(
                    text(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname=:name AND pid <> pg_backend_pid()"
                    ),
                    {"name": database_name},
                )
                await connection.execute(text(f'DROP DATABASE "{database_name}"'))
        await admin_engine.dispose()
