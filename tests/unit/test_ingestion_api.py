from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import ValidationError

from fitatlas.api import (
    _ingestion_response,
    _parse_ingestion_metadata,
    require_ingestion_api_key,
)
from fitatlas.config import Settings
from fitatlas.main import app
from fitatlas.schemas import IngestionMetadata


def metadata_payload() -> dict:
    return {
        "schema_version": "1.0",
        "external_system": "fitatlas-ai-curator",
        "external_id": "xiaohongshu:note-123",
        "producer": {
            "name": "fitatlas-ai-curator",
            "version": "1.0.0",
            "model": "test-model",
        },
        "source": {
            "platform": "小红书",
            "original_url": "https://example.com/note/123",
            "author": "原作者",
        },
        "document": {
            "title": "卧推技术",
            "language": "zh-CN",
            "tags": [" 卧推 ", "胸部", "卧推", ""],
        },
        "provenance": {
            "transformation": "ai_normalized",
            "notes": "测试整理",
        },
    }


def test_ingestion_metadata_is_strict_and_normalizes_tags() -> None:
    metadata = IngestionMetadata.model_validate(metadata_payload())
    assert metadata.document.tags == ["卧推", "胸部"]

    invalid = metadata_payload()
    invalid["unexpected"] = True
    with pytest.raises(ValidationError):
        IngestionMetadata.model_validate(invalid)


def test_ingestion_metadata_strips_required_text_and_rejects_blanks() -> None:
    payload = metadata_payload()
    payload["source"]["platform"] = "  小红书  "
    payload["document"]["title"] = "  卧推技术  "
    metadata = IngestionMetadata.model_validate(payload)
    assert metadata.source.platform == "小红书"
    assert metadata.document.title == "卧推技术"

    payload["document"]["title"] = "   "
    with pytest.raises(ValidationError):
        IngestionMetadata.model_validate(payload)


def test_parse_ingestion_metadata_returns_structured_validation_error() -> None:
    with pytest.raises(HTTPException) as captured:
        _parse_ingestion_metadata('{"schema_version":"2.0"}')

    assert captured.value.status_code == 422
    assert captured.value.detail["code"] == "VALIDATION_ERROR"
    assert captured.value.detail["errors"]


@pytest.mark.asyncio
async def test_ingestion_api_key_authentication() -> None:
    request = SimpleNamespace(
        app=SimpleNamespace(
            state=SimpleNamespace(settings=Settings(ingestion_api_key="secret-key"))
        )
    )
    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="secret-key")
    assert await require_ingestion_api_key(request, credentials) is None

    with pytest.raises(HTTPException) as captured:
        await require_ingestion_api_key(
            request,
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="wrong-key"),
        )
    assert captured.value.status_code == 401
    assert captured.value.detail["code"] == "UNAUTHORIZED"


@pytest.mark.asyncio
async def test_ingestion_api_requires_server_key_configuration() -> None:
    request = SimpleNamespace(
        app=SimpleNamespace(state=SimpleNamespace(settings=Settings(ingestion_api_key=None)))
    )
    with pytest.raises(HTTPException) as captured:
        await require_ingestion_api_key(request, None)
    assert captured.value.status_code == 503
    assert captured.value.detail["code"] == "INGESTION_API_NOT_CONFIGURED"


def test_ingestion_response_contains_polling_url() -> None:
    import uuid

    request_id = uuid.uuid4()
    document_id = uuid.uuid4()
    job_id = uuid.uuid4()
    result = _ingestion_response(
        request_id=request_id,
        document_id=document_id,
        job_id=job_id,
        operation="created",
        current_status="queued",
        digest="a" * 64,
    )
    assert result.status_url == f"/api/v1/ingestion-jobs/{job_id}"
    assert result.operation == "created"


def test_openapi_exposes_ingestion_contract_and_bearer_security() -> None:
    specification = app.openapi()
    operation = specification["paths"]["/api/v1/ingestions"]["post"]
    assert operation["security"] == [{"IngestionApiKey": []}]
    assert {"200", "202", "401", "409", "413", "415", "422", "503"}.issubset(operation["responses"])
    assert specification["components"]["securitySchemes"]["IngestionApiKey"] == {
        "type": "http",
        "scheme": "bearer",
    }
    documents_schema = specification["paths"]["/api/v1/documents"]["get"]["responses"]["200"][
        "content"
    ]["application/json"]["schema"]
    assert documents_schema["$ref"].endswith("/DocumentPage")
