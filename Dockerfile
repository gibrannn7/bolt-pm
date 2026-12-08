# Multi-stage lightweight image for BOLT-PM v1.0 (Engine + Read-Only Dashboard)

# Stage 1: Build React 19 + Vite Swiss-Quant Dashboard
FROM node:22-alpine AS web-builder
WORKDIR /web
COPY dashboard/web/package.json dashboard/web/package-lock.json ./
RUN npm ci
COPY dashboard/web/ ./
RUN npm run build

# Stage 2: Minimal Python 3.12-slim Runtime
FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PYTHONPATH=/app

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt pyproject.toml ./
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY scripts/ ./scripts/
COPY dashboard/api/ ./dashboard/api/
COPY --from=web-builder /web/dist ./dashboard/web/dist

RUN mkdir -p /app/data /app/logs /app/reports

EXPOSE 8081

CMD ["python", "-m", "src.main"]
