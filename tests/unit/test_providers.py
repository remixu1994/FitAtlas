import json
import math

import httpx
import pytest

from fitatlas.config import Settings
from fitatlas.services.providers import (
    EmbeddingProviderError,
    TeiEmbeddingProvider,
    create_embedding_provider,
    normalize_and_validate_embeddings,
)


def test_normalize_and_validate_embeddings() -> None:
    vectors = normalize_and_validate_embeddings(
        [[3, 4, 0], [0.0, 0.0, 2.0]],
        expected_count=2,
        dimensions=3,
    )

    assert vectors[0] == pytest.approx([0.6, 0.8, 0.0])
    assert math.sqrt(sum(value * value for value in vectors[1])) == pytest.approx(1.0)


@pytest.mark.parametrize(
    ("vectors", "message"),
    [
        ({"embedding": [1, 2, 3]}, "必须是向量数组"),
        ([[1, 2, 3]], "数量不匹配"),
        ([[1, 2]], "维度不匹配"),
        ([[1, float("inf"), 3]], "非有限数值"),
        ([[0, 0, 0]], "范数为零"),
    ],
)
def test_normalize_and_validate_embeddings_rejects_invalid_data(
    vectors: object,
    message: str,
) -> None:
    with pytest.raises(EmbeddingProviderError, match=message):
        normalize_and_validate_embeddings(
            vectors,
            expected_count=2 if "数量" in message else 1,
            dimensions=3,
        )


@pytest.mark.asyncio
async def test_tei_provider_batches_requests_and_normalizes() -> None:
    requests: list[dict[str, list[str]]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        requests.append(payload)
        vectors = [[3.0, 4.0, 0.0] for _ in payload["inputs"]]
        return httpx.Response(200, json=vectors)

    provider = TeiEmbeddingProvider(
        "http://tei:80/",
        "BAAI/bge-m3",
        dimensions=3,
        batch_size=2,
        transport=httpx.MockTransport(handler),
    )

    vectors = await provider.embed(["a", "b", "c", "d", "e"])

    assert [request["inputs"] for request in requests] == [["a", "b"], ["c", "d"], ["e"]]
    assert len(vectors) == 5
    assert vectors[0] == pytest.approx([0.6, 0.8, 0.0])


@pytest.mark.asyncio
async def test_tei_provider_sends_api_key() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer secret"
        return httpx.Response(200, json=[[1.0, 0.0, 0.0]])

    provider = TeiEmbeddingProvider(
        "http://tei:80",
        "BAAI/bge-m3",
        dimensions=3,
        api_key="secret",
        transport=httpx.MockTransport(handler),
    )

    await provider.embed(["query"])


@pytest.mark.asyncio
async def test_tei_provider_reports_http_error() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="model unavailable")

    provider = TeiEmbeddingProvider(
        "http://tei:80",
        "BAAI/bge-m3",
        dimensions=3,
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(EmbeddingProviderError, match="HTTP 503"):
        await provider.embed(["query"])


@pytest.mark.asyncio
async def test_embedding_providers_accept_empty_input() -> None:
    tei = TeiEmbeddingProvider("http://tei:80", "BAAI/bge-m3")

    assert await tei.embed([]) == []


def test_factory_creates_tei_provider() -> None:
    settings = Settings(
        _env_file=None,
        embedding_provider="tei",
        embedding_base_url="http://tei:80",
    )

    provider = create_embedding_provider(settings)

    assert isinstance(provider, TeiEmbeddingProvider)
    assert provider.model_name == "BAAI/bge-m3"


def test_factory_requires_tei_base_url() -> None:
    settings = Settings(_env_file=None, embedding_provider="tei")

    with pytest.raises(ValueError, match="FITATLAS_EMBEDDING_BASE_URL"):
        create_embedding_provider(settings)


def test_factory_rejects_unknown_provider() -> None:
    settings = Settings(_env_file=None, embedding_provider="unknown")

    with pytest.raises(ValueError, match="不支持"):
        create_embedding_provider(settings)


def test_factory_rejects_removed_local_provider() -> None:
    settings = Settings(_env_file=None, embedding_provider="local")

    with pytest.raises(ValueError, match="当前镜像仅支持 tei"):
        create_embedding_provider(settings)
