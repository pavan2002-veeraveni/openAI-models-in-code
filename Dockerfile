# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Stage 1: Build the React + TypeScript frontend
# ---------------------------------------------------------------------------
FROM node:22-alpine AS frontend-builder

WORKDIR /app/frontend

COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./

# Empty string => same-origin /api/* calls when served by FastAPI.
# Override at build time if the API is hosted on a separate origin.
ARG VITE_API_URL=""
ENV VITE_API_URL=${VITE_API_URL}

RUN npm run build

# ---------------------------------------------------------------------------
# Stage 2: Install Python dependencies into an isolated virtualenv
# ---------------------------------------------------------------------------
FROM python:3.13-slim AS python-builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app/backend

COPY backend/requirements.txt ./

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip \
    && /opt/venv/bin/pip install -r requirements.txt

# ---------------------------------------------------------------------------
# Stage 3: Minimal non-root runtime image (FastAPI + built SPA)
# ---------------------------------------------------------------------------
FROM python:3.13-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    FRONTEND_DIST=/app/frontend/dist \
    ASSESSMENT_DB=/app/data/assessment.sqlite3 \
    ASSESSMENT_LEDGER=/app/data/usage.jsonl \
    OPENAI_MINI_MODEL=gpt-4o-mini \
    OPENAI_FRONTIER_MODEL=gpt-4o \
    OPENAI_TIMEOUT_SECONDS=20 \
    LOG_LEVEL=INFO \
    CORS_ORIGINS=http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000

RUN groupadd --gid 10001 appuser \
    && useradd --uid 10001 --gid 10001 --create-home --home-dir /home/appuser --shell /usr/sbin/nologin appuser \
    && mkdir -p /app/backend /app/frontend /app/data \
    && chown -R appuser:appuser /app

WORKDIR /app/backend

COPY --from=python-builder /opt/venv /opt/venv
COPY --chown=appuser:appuser backend/app ./app
COPY --from=frontend-builder --chown=appuser:appuser /app/frontend/dist /app/frontend/dist

VOLUME ["/app/data"]

USER appuser

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
