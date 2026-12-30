# 01 — Codebase Structure & Tech Stack

## Technology Stack

| Layer | Technology | Version / Runtime |
| --- | --- | --- |
| Frontend | React, TypeScript, Vite, `lucide-react` | Node.js 22 (Docker) / 24 (local dev verified), Vite `8.4.6` |
| Backend API | FastAPI, Pydantic v2, Uvicorn (`[standard]`) | Python `3.13`, `fastapi 0.170.4`, `uvicorn 0.58.0` |
| Provider SDK | Official `openai` Python SDK | `openai 2.54.0` (sync `OpenAI` + async `AsyncOpenAI`) |
| Persistence | SQLite (WAL mode + auto-migration) + append-only JSONL | Built-in `sqlite3` + `threading.Lock` |
| Testing | `pytest`, FastAPI `TestClient` (`httpx`) | `pytest 8.4.2`, `httpx 0.29.0` |
| Container | Multi-stage Docker (`node:22-alpine` → `python:3.13-slim`) | Image `openai-models-assessment-app:local` (`~300MB`) |
| CI/CD | GitHub Actions | Single workflow: `.github/workflows/ci-cd.yml` |

## Directory Tree

```text
OpenAI-Models-Assessment-App/
├── .dockerignore                  # Excludes secrets, .venv, node_modules, caches, docs from build context
├── .gitignore                     # Ignores .env, .venv, backend/data, node_modules, dist
├── Dockerfile                     # 3-stage production build (React SPA + FastAPI, non-root appuser)
├── README.md                      # Top-level quick start and overview
├── .github/
│   └── workflows/
│       └── ci-cd.yml              # Single CI/CD pipeline (secret scan, pytest, Vite build, Docker smoke & GHCR)
├── backend/
│   ├── .env.example               # Placeholder environment variables only (no secrets)
│   ├── .gitignore                 # Backend-local ignores (.env, .venv, data, caches)
│   ├── requirements.txt           # Pinned dependency ranges for FastAPI, Uvicorn, OpenAI, pytest, httpx
│   ├── app/
│   │   ├── __init__.py
│   │   ├── core.py                # Core services, guardrails, OpenAI wrapper, ledger, pricing, policy, rate limiter
│   │   └── main.py                # FastAPI routes, SSE streaming, CORS, rate-limit middleware, optional SPA serving
│   ├── scripts/
│   │   ├── __init__.py
│   │   └── verify_tasks.py        # Single-command CLI harness generating docs/evidence/*
│   └── tests/
│       ├── test_api.py            # Baseline API smoke tests (4 tests)
│       ├── test_core.py           # Baseline core unit tests (6 tests)
│       └── test_guardrails_and_tasks.py  # Comprehensive QA suite (32 tests)
├── frontend/
│   ├── index.html                 # HTML entry shell ("Model Lab · OpenAI Assessment")
│   ├── package.json               # Dependencies & scripts (dev, build, preview)
│   ├── package-lock.json          # Deterministic lockfile used by `npm ci`
│   ├── tsconfig.json              # Strict TypeScript compiler configuration
│   ├── vite.config.ts             # Vite build config (dev port 5173, outDir: dist)
│   └── src/
│       ├── main.tsx               # React root mounting App + style.css
│       ├── style.css              # Design system and responsive console layout
│       ├── ui.tsx                 # 5-tab Assessment Console UI
│       └── vite-env.d.ts          # Vite client type declarations (import.meta.env, CSS imports)
└── docs/
    ├── README.md                  # Documentation index
    ├── 01-codebase-structure.md   # This document
    ├── 02-system-design.md        # Architecture, diagrams, DB/JSONL schemas, API contracts
    ├── 03-implementation.md       # Tasks 1–5, guardrails, UI, env vars
    ├── 04-execution-guide.md      # Local, Docker, live mode, troubleshooting
    ├── 05-testing-and-results.md  # Full 42-test catalog, verified results, scorecard
    ├── 06-docker-and-cicd.md      # Dockerfile & GitHub Actions pipeline details
    ├── original-master-prompt.md  # Assessment master prompt
    ├── verification.txt           # Short verification summary
    └── evidence/
        ├── task-verification-report.md  # Latest harness report
        └── guardrail-logs.jsonl         # Structured guardrail log lines
```

## Key File Responsibilities

### Backend (`backend/app/`)
- **`core.py`** — Single home for domain logic and provider safety:
  - Constants & limits (`MAX_ATTEMPTS`, `MAX_HOPS`, `MAX_INPUT_CHARS`, `MAX_OUTPUT_TOKENS`, `MAX_TOTAL_ESTIMATED_TOKENS`, `MAX_OUTPUT_CHARS`, `MAX_STREAM_CHUNKS`, `COMPLEXITY_CHAR_THRESHOLD`)
  - Structured JSON event logging with secret redaction (`emit_event`, `redact_secrets`)
  - Validated runtime config (`get_timeout_seconds`, `get_max_attempts`, `load_pricing_catalog`, `pricing_metadata`, `model_config`)
  - Shared pre-call validation (`enforce_budget`)
  - Output validation & structured JSON validation (`validate_output`, `validate_json_output`)
  - OpenAI sync completion wrapper with bounded retries & exponential backoff (`complete`, `transient_error`, `_client`)
  - Offline mock simulator (`mock_completion`)
  - Concurrency-safe persistence (`init_db` with WAL + auto-migration, `record_call`, `save_completion`, `save_failure`, `list_calls`, `ledger_summary`, `export_ledger_jsonl`)
  - Model policy router & comparator (`select_model`, `evaluate_model_policy`)
  - Deterministic quality checks & aggregation (`check_prompt_quality`, `summarize_experiment`)
  - Abuse protection & secret scanning (`SlidingWindowRateLimiter`, `scan_for_secrets`)
- **`main.py`** — FastAPI transport layer:
  - CORS middleware (`CORS_ORIGINS` env var)
  - Sliding-window rate-limit middleware (`RATE_LIMIT_PER_MIN`, exempting `/api/health`)
  - Typed Pydantic request models (`RunRequest`, `ExperimentRequest`, `PolicyEvalRequest`)
  - REST & SSE endpoints (`/api/health`, `/api/calls`, `/api/ledger/summary`, `/api/ledger/export`, `/api/status/evidence`, `/api/complete`, `/api/experiment`, `/api/policy/evaluate`, `/api/stream`)
  - Optional static SPA serving when `FRONTEND_DIST` / `frontend/dist` exists (used inside the production Docker container)

### Frontend (`frontend/src/`)
- **`ui.tsx`** — Five-tab console:
  1. **Playground** (Task 1) — prompt editor, model route, sampling controls, mock/live switch, validated output view
  2. **Parameters** (Task 2) — 10-prompt experiment runner, aggregate summary bar, per-prompt quality checks
  3. **Streaming** (Task 3) — SSE incremental display, `AbortController` cancel button, live status & chunk counter
  4. **Usage ledger** (Task 4) — call history table, mock/live indicator, cost status, **Export JSONL** button
  5. **Model policy** (Task 5) — routing diagram, live try-it router, **Compare mini vs frontier vs auto** evaluation table

### Backend Dependencies (`backend/requirements.txt`)
- `fastapi>=0.115,<1`
- `uvicorn[standard]>=0.30,<1`
- `openai>=1.50,<3`
- `pytest>=8,<9`
- `httpx>=0.27,<1`

### Frontend Dependencies (`frontend/package.json`)
- Runtime/build: `react`, `react-dom`, `lucide-react`, `vite`, `@vitejs/plugin-react`, `typescript`
- Dev types: `@types/react`, `@types/react-dom`
