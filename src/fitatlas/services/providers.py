import asyncio
import json
import math
from collections.abc import AsyncIterator, Sequence
from typing import Protocol

import anyio
import httpx

from fitatlas.config import Settings


class EmbeddingProvider(Protocol):
    @property
    def model_name(self) -> str: ...

    async def embed(self, texts: Sequence[str]) -> list[list[float]]: ...


class ChatModelProvider(Protocol):
    async def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]: ...


class RerankerProvider(Protocol):
    async def rerank(self, query: str, passages: Sequence[str]) -> list[int]: ...


class EmbeddingProviderError(RuntimeError):
    """Embedding 服务返回了不可用的响应。"""


def normalize_and_validate_embeddings(
    vectors: object,
    *,
    expected_count: int,
    dimensions: int,
) -> list[list[float]]:
    if not isinstance(vectors, list):
        raise EmbeddingProviderError("Embedding 响应必须是向量数组")
    if len(vectors) != expected_count:
        raise EmbeddingProviderError(
            f"Embedding 数量不匹配：期望 {expected_count}，实际 {len(vectors)}"
        )

    normalized: list[list[float]] = []
    for index, vector in enumerate(vectors):
        if not isinstance(vector, list) or len(vector) != dimensions:
            actual = len(vector) if isinstance(vector, list) else "非数组"
            raise EmbeddingProviderError(
                f"第 {index + 1} 个向量维度不匹配：期望 {dimensions}，实际 {actual}"
            )
        values: list[float] = []
        for value in vector:
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise EmbeddingProviderError(f"第 {index + 1} 个向量包含非数值元素")
            number = float(value)
            if not math.isfinite(number):
                raise EmbeddingProviderError(f"第 {index + 1} 个向量包含非有限数值")
            values.append(number)
        norm = math.sqrt(math.fsum(value * value for value in values))
        if norm <= 1e-12:
            raise EmbeddingProviderError(f"第 {index + 1} 个向量范数为零")
        normalized.append([value / norm for value in values])
    return normalized


class LocalBgeM3Provider:
    def __init__(
        self,
        model_name: str,
        device: str = "cpu",
        dimensions: int = 1024,
        batch_size: int = 8,
    ) -> None:
        self._model_name = model_name
        self._device = device
        self._dimensions = dimensions
        self._batch_size = batch_size
        self._model = None
        self._lock = asyncio.Lock()

    @property
    def model_name(self) -> str:
        return self._model_name

    def _load(self):
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self._model_name, device=self._device)
        return self._model

    def _encode(self, texts: Sequence[str]) -> list[list[float]]:
        vectors = self._load().encode(
            list(texts),
            normalize_embeddings=True,
            show_progress_bar=False,
            batch_size=self._batch_size,
        )
        return normalize_and_validate_embeddings(
            vectors.tolist(),
            expected_count=len(texts),
            dimensions=self._dimensions,
        )

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        async with self._lock:
            return await anyio.to_thread.run_sync(self._encode, texts)


class TeiEmbeddingProvider:
    def __init__(
        self,
        base_url: str,
        model_name: str,
        *,
        timeout: float = 120,
        dimensions: int = 1024,
        batch_size: int = 8,
        api_key: str | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model_name = model_name
        self._timeout = timeout
        self._dimensions = dimensions
        self._batch_size = batch_size
        self._api_key = api_key
        self._transport = transport

    @property
    def model_name(self) -> str:
        return self._model_name

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []

        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        vectors: list[list[float]] = []
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url,
                timeout=self._timeout,
                headers=headers,
                transport=self._transport,
            ) as client:
                for start in range(0, len(texts), self._batch_size):
                    batch = list(texts[start : start + self._batch_size])
                    response = await client.post("/embed", json={"inputs": batch})
                    response.raise_for_status()
                    try:
                        payload = response.json()
                    except json.JSONDecodeError as exc:
                        raise EmbeddingProviderError("TEI 返回了无效 JSON") from exc
                    vectors.extend(
                        normalize_and_validate_embeddings(
                            payload,
                            expected_count=len(batch),
                            dimensions=self._dimensions,
                        )
                    )
        except EmbeddingProviderError:
            raise
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:500]
            raise EmbeddingProviderError(
                f"TEI 请求失败（HTTP {exc.response.status_code}）：{detail}"
            ) from exc
        except httpx.HTTPError as exc:
            raise EmbeddingProviderError(f"无法连接 TEI：{exc}") from exc
        return vectors


class OpenAICompatibleChatProvider:
    def __init__(self, settings: Settings) -> None:
        self.base_url = (settings.llm_base_url or "").rstrip("/")
        self.api_key = settings.llm_api_key
        self.model = settings.llm_model
        self.timeout = settings.llm_timeout_seconds

    async def stream(self, messages: list[dict[str, str]]) -> AsyncIterator[str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {"model": self.model, "messages": messages, "temperature": 0.1, "stream": True}
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            async with client.stream(
                "POST", f"{self.base_url}/chat/completions", headers=headers, json=payload
            ) as response:
                response.raise_for_status()
                async for line in response.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    data = line[6:]
                    if data == "[DONE]":
                        break
                    payload = json.loads(data)
                    token = payload.get("choices", [{}])[0].get("delta", {}).get("content")
                    if token:
                        yield token


class IdentityReranker:
    async def rerank(self, query: str, passages: Sequence[str]) -> list[int]:
        return list(range(len(passages)))


def create_embedding_provider(settings: Settings) -> EmbeddingProvider:
    provider = settings.embedding_provider.strip().lower()
    common = {
        "dimensions": settings.embedding_dimensions,
        "batch_size": settings.embedding_batch_size,
    }
    if provider == "local":
        return LocalBgeM3Provider(
            settings.embedding_model,
            settings.embedding_device,
            **common,
        )
    if provider == "tei":
        if not settings.embedding_base_url:
            raise ValueError("使用 TEI Provider 时必须配置 FITATLAS_EMBEDDING_BASE_URL")
        return TeiEmbeddingProvider(
            settings.embedding_base_url,
            settings.embedding_model,
            timeout=settings.embedding_timeout_seconds,
            api_key=settings.embedding_api_key,
            **common,
        )
    raise ValueError(f"不支持的 Embedding Provider: {settings.embedding_provider}")
