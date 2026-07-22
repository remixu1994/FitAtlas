import uuid
from datetime import date, datetime

from pydantic import BaseModel, Field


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
