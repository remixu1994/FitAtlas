from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="FITATLAS_", env_file=".env", extra="ignore", case_sensitive=False
    )

    env: str = "development"
    database_url: str = "postgresql+asyncpg://fitatlas:fitatlas@localhost:5432/fitatlas"
    upload_dir: Path = Path("data/uploads")
    embedding_provider: str = "local"
    embedding_model: str = "BAAI/bge-m3"
    embedding_device: str = "cpu"
    embedding_base_url: str | None = None
    embedding_api_key: str | None = None
    embedding_timeout_seconds: float = Field(default=120, ge=1, le=600)
    embedding_dimensions: int = Field(default=1024, ge=1, le=65536)
    embedding_batch_size: int = Field(default=8, ge=1, le=32)
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    llm_model: str | None = None
    llm_timeout_seconds: float = 90
    vector_candidates: int = Field(default=20, ge=1, le=100)
    keyword_candidates: int = Field(default=20, ge=1, le=100)
    context_limit: int = Field(default=8, ge=1, le=20)
    min_vector_similarity: float = Field(default=0.40, ge=-1, le=1)
    retrieval_trace: bool = False
    ingestion_api_key: str | None = None
    max_upload_mb: int = Field(default=25, ge=1, le=200)
    background_worker: bool = True
    chunk_tokens: int = Field(default=400, ge=100, le=1200)
    chunk_overlap_tokens: int = Field(default=60, ge=0, le=300)

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_base_url and self.llm_model)

    @property
    def alembic_database_url(self) -> str:
        return self.database_url.replace("%", "%%")


@lru_cache
def get_settings() -> Settings:
    return Settings()
