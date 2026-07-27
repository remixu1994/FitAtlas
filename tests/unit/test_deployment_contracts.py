from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_initial_migration_is_frozen_from_live_orm_metadata() -> None:
    migration = (ROOT / "migrations/versions/0001_initial.py").read_text(encoding="utf-8")

    assert "from fitatlas.models import Base" not in migration
    assert "Base.metadata" not in migration
    assert 'op.create_table(\n        "documents"' in migration
    assert 'op.create_table(\n        "ingestion_jobs"' in migration


def test_api_image_is_tei_only_and_upload_volume_is_writable() -> None:
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert "fitatlas-uploads:/data/uploads" in compose
    assert "/models/huggingface" not in compose
    assert "/models/huggingface" not in dockerfile
    assert "sentence-transformers" not in pyproject
    assert "./data/uploads:/data/uploads" not in compose
    assert "ARG FITATLAS_UID=10001" in dockerfile
    assert "ARG FITATLAS_GID=10001" in dockerfile


def test_github_image_workflow_initializes_container_driver_buildx() -> None:
    workflow = (ROOT / ".github/workflows/publish-api-image.yml").read_text(encoding="utf-8")

    assert "docker/setup-buildx-action@" in workflow
    assert "driver: docker-container" in workflow
    assert "cache-to: type=gha,mode=max" in workflow
