from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from fitatlas.api import router
from fitatlas.config import get_settings
from fitatlas.database import SessionLocal, engine
from fitatlas.services.ingestion import IngestionWorker
from fitatlas.services.providers import create_embedding_provider
from fitatlas.services.retrieval import RetrievalService

PACKAGE_DIR = Path(__file__).parent


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    embeddings = create_embedding_provider(settings)
    worker = IngestionWorker(settings, embeddings)
    app.state.settings = settings
    app.state.embeddings = embeddings
    app.state.retrieval = RetrievalService(settings, embeddings)
    app.state.ingestion_worker = worker
    app.state.session_factory = SessionLocal
    await worker.start()
    yield
    await worker.stop()
    await engine.dispose()


app = FastAPI(
    title="FitAtlas API",
    version="0.1.0",
    description="可追溯的健身领域 RAG 知识库",
    lifespan=lifespan,
)
app.include_router(router)

frontend_dist = PACKAGE_DIR / "frontend_dist"
if (frontend_dist / "index.html").exists():
    app.mount("/", StaticFiles(directory=frontend_dist, html=True), name="frontend")
else:
    @app.get("/", include_in_schema=False)
    async def frontend_not_built() -> JSONResponse:
        return JSONResponse({
            "message": "FitAtlas API is running. Start Vite on port 5173 or build the frontend."
        })
