import asyncio
import json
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


class LocalBgeM3Provider:
    def __init__(self, model_name: str, device: str = "cpu") -> None:
        self._model_name = model_name
        self._device = device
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
            list(texts), normalize_embeddings=True, show_progress_bar=False, batch_size=8
        )
        return vectors.tolist()

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        async with self._lock:
            return await anyio.to_thread.run_sync(self._encode, texts)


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
    if settings.embedding_provider != "local":
        raise ValueError(f"不支持的 Embedding Provider: {settings.embedding_provider}")
    return LocalBgeM3Provider(settings.embedding_model, settings.embedding_device)
