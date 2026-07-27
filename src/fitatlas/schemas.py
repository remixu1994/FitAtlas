import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class IngestionProducer(StrictModel):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._-]+$")
    version: str | None = Field(default=None, max_length=50)
    run_id: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=200)
    prompt_version: str | None = Field(default=None, max_length=100)


class IngestionSource(StrictModel):
    platform: str = Field(min_length=1, max_length=50)
    original_url: str | None = Field(default=None, max_length=2000)
    author: str | None = Field(default=None, max_length=200)
    published_at: date | None = None
    copyright_note: str | None = Field(default=None, max_length=4000)


class IngestionDocument(StrictModel):
    title: str = Field(min_length=1, max_length=300)
    language: str = Field(default="zh-CN", min_length=2, max_length=20)
    tags: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, tags: list[str]) -> list[str]:
        normalized: list[str] = []
        for tag in tags:
            value = tag.strip()
            if not value:
                continue
            if len(value) > 50:
                raise ValueError("每个标签不能超过 50 个字符")
            if value not in normalized:
                normalized.append(value)
        return normalized


class IngestionProvenance(StrictModel):
    transformation: str = Field(default="ai_normalized", max_length=50)
    source_content_sha256: str | None = Field(default=None, pattern=r"^[a-fA-F0-9]{64}$")
    notes: str | None = Field(default=None, max_length=4000)


class IngestionMetadata(StrictModel):
    schema_version: Literal["1.0"] = "1.0"
    external_system: str = Field(
        min_length=1,
        max_length=100,
        pattern=r"^[A-Za-z0-9._-]+$",
    )
    external_id: str = Field(
        min_length=1,
        max_length=200,
        pattern=r"^[A-Za-z0-9._:-]+$",
    )
    producer: IngestionProducer
    source: IngestionSource
    document: IngestionDocument
    provenance: IngestionProvenance = Field(default_factory=IngestionProvenance)


class IngestionResponse(BaseModel):
    request_id: uuid.UUID
    document_id: uuid.UUID
    job_id: uuid.UUID | None
    operation: Literal["created", "updated", "unchanged"]
    status: str
    content_sha256: str
    status_url: str | None


class DocumentCreated(BaseModel):
    document_id: uuid.UUID
    job_id: uuid.UUID
    status: str = "queued"


class JobRead(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    status: str
    stage: str
    error: str | None
    attempts: int
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class DocumentRead(BaseModel):
    id: uuid.UUID
    title: str
    platform: str
    original_url: str | None
    author: str | None
    published_at: date | None
    language: str
    filename: str
    status: str
    tags: list[str]
    created_at: datetime


class DocumentPage(BaseModel):
    items: list[DocumentRead]
    total: int
    limit: int
    offset: int


class SearchRequest(BaseModel):
    query: str = Field(min_length=2, max_length=1000)
    limit: int | None = Field(default=None, ge=1, le=20)


class Citation(BaseModel):
    id: str
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    title: str
    platform: str
    original_url: str | None
    author: str | None
    page_number: int | None
    heading_path: list[str]
    start_time: str | None
    end_time: str | None


class SearchHit(BaseModel):
    citation: Citation
    content: str
    score: float
    vector_rank: int | None
    keyword_rank: int | None


class SearchResponse(BaseModel):
    query: str
    normalized_query: str
    results: list[SearchHit]


class ChatRequest(BaseModel):
    query: str = Field(min_length=2, max_length=2000)
    conversation_id: uuid.UUID | None = None


class ErrorResponse(BaseModel):
    detail: str
