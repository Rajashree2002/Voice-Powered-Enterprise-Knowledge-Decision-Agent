FROM node:22-bookworm-slim AS frontend
WORKDIR /build
COPY ui-react/package.json ui-react/package-lock.json ./
RUN npm ci
COPY ui-react/ ./
RUN npm run build

FROM python:3.11-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr libgomp1 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt ./
RUN pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch>=2.3.0' \
    && pip install --no-cache-dir -r requirements.txt \
    && python -m spacy download en_core_web_sm
COPY api api
COPY configs/settings.py configs/settings.py
COPY ingestion ingestion
COPY retrieval retrieval
COPY scripts scripts
COPY input/Plant input/Plant
COPY input/Manufacturing input/Manufacturing
COPY --from=frontend /build/dist ui-react/dist
RUN groupadd --gid 10001 copilot && useradd --uid 10001 --gid 10001 --create-home copilot \
    && mkdir -p /app/data/uploads && chown -R copilot:copilot /app/data
USER 10001:10001
CMD ["python", "-m", "uvicorn", "api.main:app", "--host", "127.0.0.1", "--port", "8000"]
