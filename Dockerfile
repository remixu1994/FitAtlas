FROM python:3.12.9-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/models/huggingface

WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends curl libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .
COPY alembic.ini ./
COPY migrations ./migrations

RUN addgroup --system fitatlas && adduser --system --ingroup fitatlas fitatlas \
    && mkdir -p /data/uploads /models/huggingface \
    && chown -R fitatlas:fitatlas /app /data /models
USER fitatlas

EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && uvicorn fitatlas.main:app --host 0.0.0.0 --port 8000"]
