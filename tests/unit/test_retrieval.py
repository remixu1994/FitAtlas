import uuid
from types import SimpleNamespace

from fitatlas.services.retrieval import reciprocal_rank_fusion


def chunk(chunk_id: uuid.UUID):
    return SimpleNamespace(id=chunk_id)


def test_rrf_rewards_results_found_by_both_retrievers() -> None:
    shared, vector_only, keyword_only = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    results = reciprocal_rank_fusion(
        [(chunk(vector_only), 0.1), (chunk(shared), 0.2)],
        [(chunk(keyword_only), 0.8), (chunk(shared), 0.7)],
    )
    assert results[0].chunk.id == shared
    assert results[0].vector_rank == 2
    assert results[0].keyword_rank == 2


def test_rrf_records_individual_rank() -> None:
    item_id = uuid.uuid4()
    result = reciprocal_rank_fusion([(chunk(item_id), 0.2)], [])[0]
    assert result.vector_rank == 1
    assert result.keyword_rank is None
