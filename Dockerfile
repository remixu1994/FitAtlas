FROM node:24.14.0-bookworm-slim AS frontend-build

WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12.9-slim-bookworm AS runtime

ARG FITATLAS_UID=10001
ARG FITATLAS_GID=10001

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/models/huggingface

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends curl libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
COPY --from=frontend-build /web/dist /usr/local/lib/python3.12/site-packages/fitatlas/frontend_dist
COPY alembic.ini ./
COPY migrations ./migrations

RUN addgroup --system --gid "${FITATLAS_GID}" fitatlas \
    && adduser --system --uid "${FITATLAS_UID}" --ingroup fitatlas fitatlas \
    && mkdir -p /data/uploads /models/huggingface \
    && chown -R fitatlas:fitatlas /app /data /models
USER fitatlas

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=5 \
    CMD curl --fail --silent http://localhost:8000/health/live || exit 1
CMD ["sh", "-c", "alembic upgrade head && uvicorn fitatlas.main:app --host 0.0.0.0 --port 8000"]
