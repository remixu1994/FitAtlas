import json
import logging
import math
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from fitatlas.config import Settings
from fitatlas.models import Chunk, Document, DocumentStatus
from fitatlas.schemas import Citation, SearchHit, SearchResponse
from fitatlas.services.providers import EmbeddingProvider
from fitatlas.services.text import normalize_query, tokenize_for_search

trace_logger = logging.getLogger("fitatlas.retrieval_trace")


class RetrievalTrace:
    def __init__(self, enabled: bool) -> None:
        self.enabled = enabled
        self.trace_id = str(uuid.uuid4())
        self.started = time.perf_counter()
        self.sequence = 0

    def event(self, name: str, **details: Any) -> None:
        if not self.enabled:
            return
        self.sequence += 1
        payload = {
            "trace_id": self.trace_id,
            "seq": self.sequence,
            "elapsed_ms": round((time.perf_counter() - self.started) * 1000, 3),
            "event": name,
            **details,
        }
        trace_logger.info("RETRIEVAL_TRACE %s", json.dumps(payload, ensure_ascii=False))


@dataclass(slots=True)
class RankedChunk:
    chunk: Chunk
    vector_rank: int | None = None
    keyword_rank: int | None = None
    score: float = 0.0


def reciprocal_rank_fusion(
    vector_rows: list[tuple[Chunk, float]], keyword_rows: list[tuple[Chunk, float]], k: int = 60
) -> list[RankedChunk]:
    combined: dict[uuid.UUID, RankedChunk] = {}
    for rank, (chunk, _) in enumerate(vector_rows, start=1):
        item = combined.setdefault(chunk.id, RankedChunk(chunk))
        item.vector_rank = rank
        item.score += 1 / (k + rank)
    for rank, (chunk, _) in enumerate(keyword_rows, start=1):
        item = combined.setdefault(chunk.id, RankedChunk(chunk))
        item.keyword_rank = rank
        item.score += 1 / (k + rank)
    return sorted(combined.values(), key=lambda item: item.score, reverse=True)


class RetrievalService:
    def __init__(self, settings: Settings, embeddings: EmbeddingProvider) -> None:
        self.settings = settings
        self.embeddings = embeddings

    async def search(
        self, session: AsyncSession, query: str, limit: int | None = None
    ) -> SearchResponse:
        trace = RetrievalTrace(self.settings.retrieval_trace)
        trace.event("search.started", query=query, requested_limit=limit)

        normalized = normalize_query(query)
        trace.event("query.normalized", original=query, normalized=normalized)

        stage_started = time.perf_counter()
        trace.event("postgres.published_count.started")
        published_count = await session.scalar(
            select(func.count()).select_from(Chunk).join(Document).where(
                Document.status == DocumentStatus.published
            )
        )
        trace.event(
            "postgres.published_count.completed",
            duration_ms=round((time.perf_counter() - stage_started) * 1000, 3),
            published_chunks=published_count or 0,
        )
        if not published_count:
            trace.event("search.completed", result_count=0, reason="empty_knowledge_base")
            return SearchResponse(query=query, normalized_query=normalized, results=[])

        stage_started = time.perf_counter()
        trace.event(
            "tei.embedding.started",
            provider=type(self.embeddings).__name__,
            endpoint=self.settings.embedding_base_url,
            model=self.embeddings.model_name,
            request={"inputs": [normalized]},
        )
        vector = (await self.embeddings.embed([normalized]))[0]
        trace.event(
            "tei.embedding.completed",
            duration_ms=round((time.perf_counter() - stage_started) * 1000, 3),
            response={
                "vectors": 1,
                "dimensions": len(vector),
                "l2_norm": round(math.sqrt(math.fsum(value * value for value in vector)), 6),
                "preview": [round(value, 6) for value in vector[:8]],
            },
        )
        load_source = selectinload(Chunk.document).selectinload(Document.source)

        distance = Chunk.embedding.cosine_distance(vector).label("distance")
        vector_stmt = (
            select(Chunk, distance)
            .join(Chunk.document)
            .where(
                Document.status == DocumentStatus.published,
                distance <= 1 - self.settings.min_vector_similarity,
            )
            .options(load_source)
            .order_by(distance)
            .limit(self.settings.vector_candidates)
        )
        stage_started = time.perf_counter()
        trace.event(
            "postgres.vector_search.started",
            parameters={
                "vector_dimensions": len(vector),
                "min_similarity": self.settings.min_vector_similarity,
                "max_distance": 1 - self.settings.min_vector_similarity,
                "limit": self.settings.vector_candidates,
            },
        )
        vector_rows = list((await session.execute(vector_stmt)).tuples())
        trace.event(
            "postgres.vector_search.completed",
            duration_ms=round((time.perf_counter() - stage_started) * 1000, 3),
            candidate_count=len(vector_rows),
            candidates=[
                {
                    "rank": rank,
                    "chunk_id": str(chunk.id),
                    "document_id": str(chunk.document_id),
                    "title": chunk.document.title,
                    "distance": round(float(row_distance), 6),
                    "similarity": round(1 - float(row_distance), 6),
                }
                for rank, (chunk, row_distance) in enumerate(vector_rows, start=1)
            ],
        )

        tokens = [
            re.sub(r"[^\w\u4e00-\u9fff-]+", "", token)
            for token in tokenize_for_search(normalized).split()
        ]
        tsquery_text = " OR ".join(token for token in tokens if token)
        trace.event("query.keyword_tokens", tokens=tokens, tsquery=tsquery_text)
        keyword_rows: list[tuple[Chunk, float]] = []
        if tsquery_text:
            tsquery = func.websearch_to_tsquery("simple", tsquery_text)
            rank = func.ts_rank_cd(Chunk.search_vector, tsquery).label("rank")
            keyword_stmt = (
                select(Chunk, rank)
                .join(Chunk.document)
                .where(
                    Document.status == DocumentStatus.published,
                    Chunk.search_vector.op("@@")(tsquery),
                )
                .options(load_source)
                .order_by(desc(rank))
                .limit(self.settings.keyword_candidates)
            )
            stage_started = time.perf_counter()
            trace.event(
                "postgres.keyword_search.started",
                parameters={
                    "configuration": "simple",
                    "tsquery": tsquery_text,
                    "limit": self.settings.keyword_candidates,
                },
            )
            keyword_rows = list((await session.execute(keyword_stmt)).tuples())
            trace.event(
                "postgres.keyword_search.completed",
                duration_ms=round((time.perf_counter() - stage_started) * 1000, 3),
                candidate_count=len(keyword_rows),
                candidates=[
                    {
                        "rank": row_rank,
                        "chunk_id": str(chunk.id),
                        "document_id": str(chunk.document_id),
                        "title": chunk.document.title,
                        "ts_rank": round(float(keyword_score), 6),
                    }
                    for row_rank, (chunk, keyword_score) in enumerate(keyword_rows, start=1)
                ],
            )
        else:
            trace.event("postgres.keyword_search.skipped", reason="no_search_tokens")

        fused = reciprocal_rank_fusion(vector_rows, keyword_rows)
        result_limit = limit or self.settings.context_limit
        trace.event(
            "rrf.completed",
            k=60,
            result_limit=result_limit,
            candidates=[
                {
                    "rank": rank,
                    "chunk_id": str(item.chunk.id),
                    "document_id": str(item.chunk.document_id),
                    "title": item.chunk.document.title,
                    "vector_rank": item.vector_rank,
                    "keyword_rank": item.keyword_rank,
                    "rrf_score": round(item.score, 6),
                }
                for rank, item in enumerate(fused[:result_limit], start=1)
            ],
        )
        hits = []
        for index, item in enumerate(fused[:result_limit], start=1):
            chunk, document, source = item.chunk, item.chunk.document, item.chunk.document.source
            citation = Citation(
                id=f"S{index}", chunk_id=chunk.id, document_id=document.id, title=document.title,
                platform=source.platform, original_url=source.original_url, author=source.author,
                page_number=chunk.page_number, heading_path=chunk.heading_path,
                start_time=chunk.start_time, end_time=chunk.end_time,
            )
            hits.append(SearchHit(
                citation=citation, content=chunk.content, score=item.score,
                vector_rank=item.vector_rank, keyword_rank=item.keyword_rank,
            ))
        trace.event("search.completed", result_count=len(hits))
        return SearchResponse(query=query, normalized_query=normalized, results=hits)
