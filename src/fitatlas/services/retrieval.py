import re
import uuid
from dataclasses import dataclass

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from fitatlas.config import Settings
from fitatlas.models import Chunk, Document, DocumentStatus
from fitatlas.schemas import Citation, SearchHit, SearchResponse
from fitatlas.services.providers import EmbeddingProvider
from fitatlas.services.text import normalize_query, tokenize_for_search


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

    async def search(self, session: AsyncSession, query: str, limit: int | None = None) -> SearchResponse:
        normalized = normalize_query(query)
        published_count = await session.scalar(
            select(func.count()).select_from(Chunk).join(Document).where(
                Document.status == DocumentStatus.published
            )
        )
        if not published_count:
            return SearchResponse(query=query, normalized_query=normalized, results=[])
        vector = (await self.embeddings.embed([normalized]))[0]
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
        vector_rows = list((await session.execute(vector_stmt)).tuples())

        tokens = [
            re.sub(r"[^\w\u4e00-\u9fff-]+", "", token)
            for token in tokenize_for_search(normalized).split()
        ]
        tsquery_text = " OR ".join(token for token in tokens if token)
        keyword_rows: list[tuple[Chunk, float]] = []
        if tsquery_text:
            tsquery = func.websearch_to_tsquery("simple", tsquery_text)
            rank = func.ts_rank_cd(Chunk.search_vector, tsquery).label("rank")
            keyword_stmt = (
                select(Chunk, rank)
                .join(Chunk.document)
                .where(Document.status == DocumentStatus.published, Chunk.search_vector.op("@@")(tsquery))
                .options(load_source)
                .order_by(desc(rank))
                .limit(self.settings.keyword_candidates)
            )
            keyword_rows = list((await session.execute(keyword_stmt)).tuples())

        fused = reciprocal_rank_fusion(vector_rows, keyword_rows)
        result_limit = limit or self.settings.context_limit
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
        return SearchResponse(query=query, normalized_query=normalized, results=hits)
