# Project Document — Model Lab (Topic 13: Implement OpenAI Models in Code)

> **Repository:** https://github.com/pavan2002-veeraveni/openAI-models-in-code  
> **Live Deployment (Vercel Services Beta):** https://openai-models-in-code.vercel.app  
> **Head Commit Audited:** `3b1cacd` (`main`)  
> **Evidence Status:** Automated tests and generated evidence reports ran in **mock / offline mode** because no `OPENAI_API_KEY` is configured in this environment. No live OpenAI model benchmarks are claimed.

---

## 1. Project Overview

### Purpose, Users, and Main Features
**Model Lab** is a local and cloud-deployable full-stack web application built for **Topic 13 — Implement OpenAI Models in Code**. It enables learners, developers, and assessment reviewers to execute, observe, and audit five practical OpenAI engineering tasks without exposing API keys to the browser or relying on unverified pricing assumptions.

- **Target users:** Assessment candidates running and evidencing Topic 13 tasks, and technical reviewers/examiners verifying implementation quality, guardrails, and logs.
- **Core features:**
  1. **Client Wrapper & Playground (Task 1):** Environment-only `OPENAI_API_KEY`, validated per-call timeout (`OPENAI_TIMEOUT_SECONDS`), bounded retries with exponential backoff and jitter, hop limit, token-budget gate, output validation/quarantine, and structured JSON logging.
  2. **Parameter Experiments (Task 2):** Fixed 10-prompt suite (`PROMPTS`), single-run endpoint (`POST /api/experiment`), 4-config sweep (`POST /api/experiment/sweep`), deterministic quality checks, and aggregate latency/token/length metrics.
  3. **Streaming & Cancellation (Task 3):** Server-Sent Events (`POST /api/stream`) with incremental chunk delivery, `stream_options={"include_usage": True}`, `AbortController`-based cancellation, chunk cap, and upstream client cleanup.
  4. **Usage & Cost Ledger (Task 4):** Concurrency-safe dual persistence to SQLite (WAL mode with auto-migration) and append-only `usage.jsonl`, summary endpoint, and redacted NDJSON export.
  5. **Model Routing Policy (Task 5):** Configurable mini/frontier model IDs routed by explicit task-type, character-length, and word-boundary marker rules, plus side-by-side `mini` vs `frontier` vs `auto` evaluation (`POST /api/policy/evaluate`).
  6. **Operational Packaging:** Multi-stage `Dockerfile`, single GitHub Actions CI/CD workflow (`.github/workflows/ci-cd.yml`) publishing to GHCR, and Vercel Services deployment (`vercel.json`).

### Scope and Key Assumptions
- **In scope:** Topic 13 Tasks 1–5, six mandatory guardrails (step/hop cap, timeout, retry, token budget, output validation/quarantine, secret hygiene), REST/SSE API, React console, automated offline tests, CLI verification harness, Docker, CI/CD, and Vercel deployment.
- **Out of scope / not implemented in this repo:**
  - **OpenAI function calling / tool-dispatch loop** (no tool registry, `tool_calls` message loop, or parallel tool execution exist — see [Section 6](#6-function-calling-implementation)).
  - **Topic 1 Stretch Task (bonus 5 marks):** Requires the separate Topic 1 agent-loop repository, which is not present in this workspace.
- **Key assumptions:**
  - Live API keys (`OPENAI_API_KEY`) are supplied externally via environment variables only.
  - Model pricing is intentionally unconfigured (`PRICE_PER_MILLION = {}`) until verified USD rates per 1M tokens are provided via `OPENAI_PRICING_JSON`; unknown costs remain `null` / `"unknown"`.
  - On Vercel Serverless Functions, `/tmp/model-lab-data/` provides writable storage per warm instance only (ephemeral across cold starts).
  - Prompt token estimation uses the heuristic `max(1, (len(text) + 3) // 4)`.

---

## 2. Requirements and Acceptance Criteria

### Topic 13 Core Requirements Mapping

| Requirement | Status | Implementation Location | Evidence |
| --- | --- | --- | --- |
| **Task 1 — Client wrapper:** env-only key, timeout, bounded retry/backoff, understandable failures | **Implemented** | [backend/app/core.py](../backend/app/core.py) (`complete`, `_client`, `transient_error`, `get_timeout_seconds`, `get_max_attempts`); [backend/app/main.py](../backend/app/main.py) (`POST /api/complete`) | `pytest` retry, hop-limit, auth-fail, missing-key, timeout tests; [guardrail-logs.jsonl](evidence/guardrail-logs.jsonl); `python -m scripts.verify_tasks --task 1` |
| **Task 2 — Parameters:** `temperature`, `top_p`, `max_tokens` measured across 10 fixed prompts | **Implemented** *(mock evidence only)* | [backend/app/core.py](../backend/app/core.py) (`PROMPTS`, `check_prompt_quality`, `summarize_experiment`); [backend/app/main.py](../backend/app/main.py) (`POST /api/experiment`, `POST /api/experiment/sweep`) | `pytest` experiment, invalid-param, quality-checker, sweep tests; [task-verification-report.md](evidence/task-verification-report.md) |
| **Task 3 — Streaming:** token-by-token streaming with graceful cancellation | **Implemented** *(live path verified via mocked `AsyncOpenAI`)* | [backend/app/main.py](../backend/app/main.py) (`POST /api/stream`); [frontend/src/ui.tsx](../frontend/src/ui.tsx) (`runStream`, `AbortController`) | `pytest` SSE chunks, pre-flight `422`, usage-only chunk, empty quarantine, cancellation, chunk cap, timeout tests; `verify_tasks --task 3` (`10` chunks, cancel persisted) |
| **Task 4 — Usage ledger:** prompt/completion tokens & cost logged to JSONL and DB | **Implemented** *(pricing unconfigured by design)* | [backend/app/core.py](../backend/app/core.py) (`init_db`, `record_call`, `ledger_summary`, `export_ledger_jsonl`, `load_pricing_catalog`, `estimate_cost`); [backend/app/main.py](../backend/app/main.py) (`/api/calls`, `/api/ledger/summary`, `/api/ledger/export`) | `pytest` known/unknown cost, invalid JSON, 20-thread concurrency, redaction, legacy migration, export, unwritable-path tests |
| **Task 5 — Model policy:** route simple tasks to mini and hard tasks to frontier; justify with data | **Implemented** *(mock routing data only)* | [backend/app/core.py](../backend/app/core.py) (`select_model`, `HARD_MARKERS`, `HARD_TASK_TYPES`, `evaluate_model_policy`); [backend/app/main.py](../backend/app/main.py) (`POST /api/policy/evaluate`) | `auto` routes `8/2` (`80%` mini / `20%` frontier) on benchmark suite; `pytest` word-boundary, threshold, invalid-override, evaluation tests |
| **Guardrail — Step / hop limit** | **Implemented** | `MAX_ATTEMPTS = 3` (env-capped at `MAX_HOPS = 5`), `MAX_STREAM_CHUNKS = 2000` | `model_hop_limit_reached` event in [guardrail-logs.jsonl](evidence/guardrail-logs.jsonl) |
| **Guardrail — Timeout** | **Implemented** | `OPENAI_TIMEOUT_SECONDS` (default `20.0`, bounds `0.1..120.0`) passed to sync & async clients | `model_timeout` events in [guardrail-logs.jsonl](evidence/guardrail-logs.jsonl) |
| **Guardrail — Retry / backoff** | **Implemented** | `transient_error()` + `min(0.8 * (2**attempt) + jitter(0..0.15), 3.0)` | `model_retry` events with `delay_s: 0.84`, `0.924`, `1.656` |
| **Guardrail — Token budget** | **Implemented** | `enforce_budget()` shared by `complete`, `experiment`, and `stream` | `budget_rejected` event + HTTP `422` pre-flight rejection tests |
| **Guardrail — Output validation / quarantine** | **Implemented** | `validate_output()`, `validate_json_output()`, empty-`choices`/missing-`message` guards | `output_quarantined` event + DB `status="quarantined"` |
| **Guardrail — Secret hygiene** | **Implemented** | Env-only key, `redact_secrets()`, `scan_for_secrets()`, `.gitignore`, CI `secret-hygiene` job | `0` findings in pytest + CI `secret-hygiene` job passed |
| **Traces & structured logs** | **Implemented** | `emit_event()` JSON logs + `assessment.api` logger | [guardrail-logs.jsonl](evidence/guardrail-logs.jsonl) |
| **Stretch Task — Topic 1 agent loop** | **Externally blocked** | Not present | Separate Topic 1 repository not included in workspace |

### Function-Calling Prompt Criteria Mapping (Honesty Audit)

| Prompt Criterion | Status in This Repository | Actual Equivalent / Gap |
| --- | --- | --- |
| Strict function schemas | **Not implemented** *(different assessment topic)* | Strict **Pydantic v2 request schemas** (`RunRequest`, `ExperimentRequest`, `PolicyEvalRequest`) and JSON helper `validate_json_output()` exist instead |
| Tool dispatch loop | **Not implemented** | Retry loop (`for attempt in range(max_attempts)`) wraps OpenAI chat completions; no tool dispatcher exists |
| Parallel tool calls | **Not implemented** | Not applicable to Topic 13; concurrency tested on JSONL/SQLite writes (`ThreadPoolExecutor(max_workers=8)`) |
| Recoverable tool errors | **Partially analogous** | Recoverable **provider** errors (`APITimeoutError`, `APIConnectionError`, `RateLimitError`, `5xx`) retry cleanly; non-retryable errors (`401`, validation) fail fast |

### Submission Deliverables Status
- Source code, tests, structured logs/traces, README, documentation, Docker image, GitHub repository, CI/CD pipeline, and live Vercel deployment: **Verified**.
- Live OpenAI API evidence (`--mode live`): **Externally blocked** (no `OPENAI_API_KEY`).
- Video demo (Loom / YouTube): **Pending** (not created or linked in repository).
- Exact-pinned Python lockfile (`==` pins): **Incomplete** (`backend/requirements.txt` uses bounded version ranges).

---

## 3. Planning and Design

### Implementation Approach & Key Decisions
1. **Separation of concerns:** Kept all provider calls, guardrails, policy logic, pricing, and persistence inside [backend/app/core.py](../backend/app/core.py) while keeping [backend/app/main.py](../backend/app/main.py) focused strictly on HTTP/SSE transport, CORS, rate limiting, and optional SPA serving.
2. **Mock-first offline safety:** Defaulted UI `RUN MODE` to **Mock / offline** so the console, tests, Docker smoke checks, CI/CD, and Vercel deployment are fully demonstrable without credentials or paid API calls.
3. **Disable overlapping SDK retries:** Configured `max_retries=0` on both `OpenAI` and `AsyncOpenAI` so the wrapper owns every attempt, timeout, backoff delay, and log event deterministically.
4. **Honest pricing catalog:** Left `PRICE_PER_MILLION` empty rather than hardcoding potentially stale model rates; unknown prices serialize as `null` / `"unknown"`, while `OPENAI_PRICING_JSON` allows runtime configuration without editing code.
5. **Single-origin production hosting:** Used `import.meta.env.VITE_API_URL ?? (import.meta.env.DEV ? 'http://localhost:8000' : '')` so local Vite dev calls `http://localhost:8000`, Docker serves both SPA and API from FastAPI on `:8000` (mapped to `:8013`), and Vercel Services routes `/api/*` to FastAPI and `/*` to Vite.
6. **Known alternatives evidenced in docs:** Local SQLite was chosen as the default relational store for zero-config portability, with automatic schema migration and configurable paths (`ASSESSMENT_DB`); serverless `/tmp` storage is noted as ephemeral versus managed PostgreSQL (e.g., Neon).

### System Architecture Diagram

```mermaid
flowchart LR
  U[User / Browser] --> FE["React + TypeScript SPA<br/>(frontend/src/ui.tsx)"]
  FE -->|"JSON / SSE"| MW["FastAPI Middleware<br/>(CORS + Rate Limiter)"]
  MW --> API["API Routes<br/>(backend/app/main.py)"]
  API --> BUDGET["enforce_budget()<br/>Chars, range & 4,000-tok cap"]
  BUDGET --> POLICY["select_model()<br/>Mini vs Frontier policy"]
  POLICY --> WRAP["OpenAI Adapter / Mock<br/>Timeout + bounded retry"]
  WRAP --> OAI["OpenAI API<br/>(env OPENAI_API_KEY only)"]
  WRAP --> VAL["validate_output() / Quarantine"]
  VAL --> DB[("SQLite WAL<br/>assessment.sqlite3")]
  VAL --> JSONL["Append-only Ledger<br/>usage.jsonl"]
  WRAP --> LOG["Structured JSON Logs<br/>(secret-redacted)"]
  DB --> API
```

### Request and Workflow Diagram

```mermaid
flowchart TD
  A[User submits prompt / experiment / stream] --> B[Pydantic schema validation]
  B -- Invalid --> C["HTTP 422 (formatted by UI extractDetail)"]
  B -- Valid --> D["select_model() + enforce_budget()"]
  D -- Over budget --> E["budget_rejected log + DB status='rejected' + HTTP 422"]
  D -- Within budget --> F{Endpoint mode?}
  F -- Stream --> G["SSE stream (include_usage=True, chunk cap)"]
  F -- Completion / Experiment --> H["complete() or mock_completion()<br/>(max 3 attempts, exp backoff)"]
  G --> I{CancelledError?}
  I -- Yes --> J["DB status='cancelled' + close AsyncOpenAI"]
  I -- No --> K[validate_output()]
  H --> K
  K -- "Empty / no choices / >50k chars" --> L["output_quarantined log + DB status='quarantined'"]
  K -- Valid --> M["record_call() -> SQLite WAL + usage.jsonl"]
  M --> N[Return JSON / SSE done to UI]
```

---

## 4. Application Architecture

### Module & File Map

| Path | Layer | Responsibilities |
| --- | --- | --- |
| [backend/app/core.py](../backend/app/core.py) | Domain / Provider / Persistence | Guardrail constants, `redact_secrets()`, `emit_event()`, validated env loaders, `init_db()` with WAL + auto-migration, `record_call()`, `list_calls()`, `ledger_summary()`, `export_ledger_jsonl()`, `select_model()`, `enforce_budget()`, `validate_output()`, `validate_json_output()`, `complete()`, `mock_completion()`, `check_prompt_quality()`, `summarize_experiment()`, `evaluate_model_policy()`, `SlidingWindowRateLimiter`, `scan_for_secrets()` |
| [backend/app/main.py](../backend/app/main.py) | API / Transport | FastAPI app (`v1.1.0`), `CORSMiddleware`, `rate_limit_middleware`, Pydantic schemas, REST + SSE routes, optional SPA static file serving with path-traversal protection |
| [backend/scripts/verify_tasks.py](../backend/scripts/verify_tasks.py) | CLI Verification | Runnable harness (`--mode mock\|live`, `--task all\|1\|2\|3\|4\|5\|guardrails`) generating `docs/evidence/*` |
| [backend/tests/test_api.py](../backend/tests/test_api.py) | API Tests | 4 baseline integration tests |
| [backend/tests/test_core.py](../backend/tests/test_core.py) | Unit Tests | 6 baseline core unit tests |
| [backend/tests/test_guardrails_and_tasks.py](../backend/tests/test_guardrails_and_tasks.py) | QA Tests | 35 comprehensive success, failure, concurrency, redaction, migration, streaming, policy, and security tests |
| [frontend/src/main.tsx](../frontend/src/main.tsx) | Frontend Entry | Mounts `App` in `React.StrictMode` with `style.css` |
| [frontend/src/ui.tsx](../frontend/src/ui.tsx) | Frontend UI | Strictly typed (zero `any`) 5-tab console (`Playground`, `Parameters`, `Streaming`, `Usage ledger`, `Model policy`) with `extractDetail()` for FastAPI `422` error arrays |
| [frontend/src/style.css](../frontend/src/style.css) | Styling | Responsive DM Sans / Manrope theme scaled for desktop web readability (`30px` H1, `14px` body, balanced 3-column controls grid) |
| [frontend/src/vite-env.d.ts](../frontend/src/vite-env.d.ts) | Types | Vite client declarations (`import.meta.env`, CSS module imports) |
| [Dockerfile](../Dockerfile) | Container | 3-stage build (`node:22-alpine` → `python:3.13-slim` builder → `python:3.13-slim` non-root UID `10001` runtime) |
| [.github/workflows/ci-cd.yml](../.github/workflows/ci-cd.yml) | CI/CD | 4-job workflow: `secret-hygiene`, `backend-test`, `frontend-build`, `docker-build-and-deploy` (smoke test + GHCR publish) |
| [vercel.json](../vercel.json) | Cloud Deploy | Vercel Services (Beta) configuration composing Vite `frontend` and FastAPI `backend` |

### Data Flow & Error Handling
- **Input path:** User action → React form → `fetch()` JSON/SSE → `rate_limit_middleware` (`429` if exceeded, `/api/health` exempt) → Pydantic request validation (`422` on invalid types/ranges) → `select_model()` → `enforce_budget()` (`422` + `status="rejected"` on overflow).
- **Provider path:** `complete()` or `stream()` calls OpenAI with explicit timeout and `max_retries=0`, OR `mock_completion()` runs locally with no network access.
- **Output & persistence path:** Output passes `validate_output()` (checking non-empty, `<= 50,000` chars, and valid `choices`/`message`). Valid outputs persist to SQLite and `usage.jsonl` with `redact_secrets()` applied; invalid outputs persist as `status="quarantined"` and raw text is never returned to the caller.
- **Error mapping:** `RuntimeError` (missing key) → `503` (or SSE `ConfigurationError`), `ValueError` (budget/validation) → `422` (or SSE `ValidationError`), unexpected errors → `502` with generic trace-safe message (no raw stack traces returned to clients).

---

## 5. Data Model and API

### Database Schema (`calls` table in SQLite)
There is one relational table (`calls`) with WAL journaling (`PRAGMA journal_mode=WAL`), `timeout=10.0`, thread lock (`_DB_LOCK`), deterministic handle closure (`contextlib.closing`), and automatic startup migration (`ALTER TABLE calls ADD COLUMN ...` for any missing column in legacy 14-column databases). No foreign-key relationships exist.

| Column | SQLite Type | Description |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | UUID call identifier |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 timestamp (`datetime.now(UTC)`) |
| `task` | `TEXT NOT NULL` | Task label (`playground`, `experiment`, `stream`, `policy:<strategy>`, etc.) |
| `model` | `TEXT NOT NULL` | Model ID executed |
| `status` | `TEXT NOT NULL` | `completed`, `failed`, `cancelled`, `rejected`, or `quarantined` |
| `input_tokens` | `INTEGER` | Prompt tokens (`NULL` when unknown) |
| `output_tokens` | `INTEGER` | Completion tokens (`NULL` when unknown) |
| `duration_ms` | `INTEGER NOT NULL` | Elapsed time in milliseconds |
| `estimated_cost` | `REAL` | USD cost or `NULL` when model is unpriced |
| `pricing_version` | `TEXT NOT NULL` | Catalog version string |
| `retries` | `INTEGER NOT NULL DEFAULT 0` | Retry count incurred |
| `decision` | `TEXT` | Routing rationale |
| `result` | `TEXT` | Redacted validated output (`NULL` on failure/quarantine) |
| `error_category` | `TEXT` | Safe exception/error class name |
| `schema_version` | `INTEGER NOT NULL DEFAULT 1` | Record schema version |
| `temperature` | `REAL` | Sampling temperature |
| `top_p` | `REAL` | Nucleus sampling value |
| `max_tokens` | `INTEGER` | Requested output token cap |
| `is_mock` | `INTEGER NOT NULL DEFAULT 0` | `1` for mock calls, `0` for live calls |
| `validation_status` | `TEXT` | `valid`, `quarantined`, `rejected`, `cancelled`, or `failed` |
| `prompt_chars` | `INTEGER` | Input character length |

### Implemented API Endpoints

| Method | Route | Purpose | Request Shape | Response Shape | Error Codes |
| --- | --- | --- | --- | --- | --- |
| `GET` | `/api/health` | Liveness & key readiness (exempt from rate limit) | — | `{status, api_key_configured, mock_mode_available, schema_version}` | — |
| `GET` | `/api/calls` | List recent call records | Query `limit` (`1..500`, default `100`) | `{calls: CallRecord[]}` | `422`, `429` |
| `GET` | `/api/ledger/summary` | Aggregate counts, tokens, mock/live split, pricing status | — | `{total_calls, mock_calls, live_calls, total_input_tokens, total_output_tokens, known_cost_usd, unknown_cost_calls, by_status, by_model, by_task, pricing}` | `429` |
| `GET` | `/api/ledger/export` | Download redacted `usage.jsonl` | Query `limit` (`1..2000`, default `500`) | `application/x-ndjson` attachment | `422`, `429` |
| `GET` | `/api/status/evidence` | Active models, guardrail limits, pricing catalog, ledger summary | — | `{api_key_configured, models, guardrails, pricing, prompts_defined, ledger}` | `429` |
| `POST` | `/api/complete` | Single completion (mock or live) | `RunRequest` | `{id, text, model, decision, input_tokens, output_tokens, duration_ms, retries, is_mock, validation_status, estimated_cost}` | `422`, `429`, `502`, `503` |
| `POST` | `/api/experiment` | Execute 10 fixed prompts with one parameter set | `ExperimentRequest` (`prompt` optional) | `{mode, settings, prompts_defined, summary, results[], note}` | `422`, `429` |
| `POST` | `/api/experiment/sweep` | Run 4 presets (`baseline`, `low-temp`, `high-temp`, `tight-max-tokens`) | `PolicyEvalRequest` | `{mode, prompts_defined, configs[], note}` | `422`, `429` |
| `POST` | `/api/policy/evaluate` | Compare `mini`, `frontier`, and `auto` across 10 prompts | `PolicyEvalRequest` | `{mode, mini_model, frontier_model, prompts_evaluated, strategies[], routing_decisions[], note}` | `422`, `429` |
| `POST` | `/api/stream` | SSE token-by-token streaming with cancel & usage capture | `RunRequest` | `text/event-stream` (`chunk`, `done`, `error` JSON events) | `422`, `429` |

---

## 6. Function Calling Implementation

**Not implemented in this repository.** This project fulfills **Topic 13 — Implement OpenAI Models in Code** (client wrapper, parameters, streaming, usage ledger, and model routing), not a function-calling / tool-dispatch agent assessment.

- There are **no** registered tool schemas, **no** assistant `tool_calls` message parsing, **no** matching `role: "tool"` message construction, and **no** parallel tool execution loop.
- What **is** implemented for structured inputs/outputs and safe error handling:
  - **Strict request validation:** Pydantic v2 schemas enforce field bounds (`prompt` `1..12000` chars, `model` literal `"auto" | "mini" | "frontier"`, `temperature` `0..2`, `top_p` `>0..1`, `max_tokens` `1..1200`).
  - **Structured JSON output helper:** `validate_json_output(content, required_keys)` in [core.py](../backend/app/core.py) validates JSON syntax, top-level object type, and required keys (unit-tested in `test_structured_json_output_validation`; not wired to a specific UI tab).
  - **Traceback leakage prevention:** API routes return safe error strings (`"Model call failed (<ExceptionType>). Check backend logs for the request trace."`) and SSE streams return `{"type": "error", "id": ..., "category": ..., "message": ...}`.

---

## 7. Reliability, Security, and Observability

### Guardrails Matrix

| Control | Actual Configuration / Implementation | Missing / Partial Notes |
| --- | --- | --- |
| **Timeout** | `OPENAI_TIMEOUT_SECONDS` (default `20.0`, validated `0.1..120.0`) passed to both `OpenAI` and `AsyncOpenAI` | No separate connect vs read timeout split |
| **Retry / backoff** | `MAX_ATTEMPTS = 3` (configurable via `OPENAI_MAX_ATTEMPTS`, max `5`), exponential backoff `min(0.8 * 2**attempt + jitter(0..0.15), 3.0)`, transient errors only | Streaming (`POST /api/stream`) does not retry mid-stream failures |
| **Hop / chunk caps** | `MAX_HOPS = 5` attempt ceiling; `MAX_STREAM_CHUNKS = 2000` SSE chunk cap | — |
| **Input / output budgets** | `MAX_INPUT_CHARS = 12000`, `MAX_OUTPUT_TOKENS = 1200`, `MAX_TOTAL_ESTIMATED_TOKENS = 4000`, `MAX_OUTPUT_CHARS = 50000` | Token estimate is a char/4 heuristic, not a `tiktoken` exact count |
| **Final-output validation** | `validate_output()` rejects empty, missing-`choices`, missing-`message`, or `>50,000`-char outputs and records `status="quarantined"` | Live streaming emits partial deltas before end-of-stream `validate_output()` |
| **Rate limiting** | In-memory `SlidingWindowRateLimiter` (`RATE_LIMIT_PER_MIN`, default `120`/min per IP; `/api/health` exempt) | In-memory per-process; does not share state across serverless instances |
| **Secret handling & redaction** | `OPENAI_API_KEY` read only via `os.getenv()`; `redact_secrets()` replaces `sk-[A-Za-z0-9_-]{20,}` with `[REDACTED_KEY]`; keys containing `api_key` stripped from structured log dicts; `.env` / `.env.local` ignored | Pattern scan targets `sk-` prefixes; arbitrary non-`sk-` secrets would not match regex |

### Structured Trace Fields & Sanitized Examples
`emit_event()` logs single-line JSON with `ts`, `event`, and context-specific fields (`call_id`, `task`, `model`, `attempt`, `next_attempt`, `delay_s`, `timeout_s`, `duration_ms`, `retries`, `limit`, `prompt_chars`, `max_tokens`, `reason`, `raw_len`, `chunks`, `validation_status`, `error_category`, `decision`, `mock`).

Verified sanitized trace file: [docs/evidence/guardrail-logs.jsonl](evidence/guardrail-logs.jsonl) (`11` lines covering `model_timeout`, `model_retry`, `model_call_succeeded`, `model_hop_limit_reached`, `budget_rejected`, and `output_quarantined`).

---

## 8. Frontend Experience

Implemented in [frontend/src/ui.tsx](../frontend/src/ui.tsx) and [frontend/src/style.css](../frontend/src/style.css):
- **Shared shell:** Sidebar navigation with live backend connection indicator (`Backend connected` / `Backend offline` and `Live API ready` / `Mock mode available`), call-count badge on `Usage ledger`, top breadcrumb bar, refresh button, and 4 KPI cards (`MODEL CALLS`, `TOKENS PROCESSED`, `KNOWN COST`, `GUARDRAILS`).
- **5 implemented views:**
  1. **Playground (`TASK 01`):** Prompt textarea, controls grid (`Model route`, `Temperature`, `Top P`, `Max tokens`, `Run mode`), run button, validated output panel (`MOCK`/`LIVE`, model, latency, tokens, cost status, validation status), and guardrail info card.
  2. **Parameters (`TASK 02`):** Controls grid, **Run 10-prompt experiment**, **Run 4-config sweep**, summary banner, sweep comparison table, and per-prompt results table with deterministic quality-check column.
  3. **Streaming (`TASK 03`):** Prompt editor, **Start stream**, **Cancel stream**, live status/chunk badge (`IDLE` / `STREAMING` / `COMPLETED` / `CANCELLED` / `ERROR` + chunk count), and incremental output pane.
  4. **Usage ledger:** Call table (`TIME / TASK`, `MODEL`, `TOKENS`, `LATENCY`, `RETRIES`, `COST`, `MODE`, `STATUS`), **Export JSONL**, and **Refresh** buttons.
  5. **Model policy (`TASK 05`):** Routing flow diagram, **Compare mini vs frontier vs auto** button & table, and interactive single-prompt router panel.
- **States:** Buttons disable while `busy`; empty ledger shows an instructional row; errors render in a styled `.error` banner using `extractDetail()` to format both string and Pydantic array `422` errors.
- **Screenshots:** No screenshot image files are committed to the repository.

---

## 9. Setup and Execution

### Prerequisites
- Python `3.10+` (`3.13.15` verified locally; `3.12` on Vercel; `3.13-slim` in Docker)
- Node.js `18+` (`24.13.0` verified locally; `22-alpine` in Docker)
- Docker Engine (optional, for containerized run)

### Environment Variables (Names Only)
`OPENAI_API_KEY`, `OPENAI_MINI_MODEL`, `OPENAI_FRONTIER_MODEL`, `OPENAI_TIMEOUT_SECONDS`, `OPENAI_MAX_ATTEMPTS`, `OPENAI_PRICING_JSON`, `OPENAI_PRICING_VERSION`, `ASSESSMENT_DB`, `ASSESSMENT_LEDGER`, `CORS_ORIGINS`, `RATE_LIMIT_PER_MIN`, `LOG_LEVEL`, `FRONTEND_DIST`, `VITE_API_URL`. (Template at [backend/.env.example](../backend/.env.example).)

### Exact Commands
```powershell
# 1. Backend install & startup (database initializes and auto-migrates on startup)
cd backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8000

# 2. Frontend install & startup (second terminal)
cd frontend
npm ci
npm run dev   # http://localhost:5173 (calls http://localhost:8000 in dev)

# 3. Run offline tests & CLI evidence harness
cd backend
.\.venv\Scripts\python.exe -m compileall -q app tests scripts
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe -m scripts.verify_tasks --mode mock
.\.venv\Scripts\python.exe -m scripts.verify_tasks --task 1   # or 2, 3, 4, 5, guardrails

# 4. Run live mode against OpenAI (requires real key in environment)
$env:OPENAI_API_KEY = "your-key-here"
.\.venv\Scripts\python.exe -m scripts.verify_tasks --mode live

# 5. Docker single-container run (port 8013 avoids port 8000 conflict on this host)
docker build -t openai-models-assessment-app:local -f Dockerfile .
docker run -d --name model-lab --restart unless-stopped -p 8013:8000 -v model-lab-data:/app/data openai-models-assessment-app:local
```

### Observed Output Summary
- `pytest -q`: `45 passed, 1 warning in 21.49s` (`StarletteDeprecationWarning` for `httpx`/`httpx2`).
- `npm run build`: `tsc -b && vite build` passed (`✓ built in 5.91s`).
- `scripts.verify_tasks --mode mock`: exited `0`, generated [docs/evidence/task-verification-report.md](evidence/task-verification-report.md) and [docs/evidence/guardrail-logs.jsonl](evidence/guardrail-logs.jsonl).

---

## 10. Testing and Verification

### Automated Test Files (`45` Tests Total)
- **[backend/tests/test_api.py](../backend/tests/test_api.py) (`4` tests):** health + mock complete, live missing key `503`, 10-row experiment, mock SSE stream.
- **[backend/tests/test_core.py](../backend/tests/test_core.py) (`6` tests):** retry recovery, non-transient fail & validation, budget rejection, model policy, DB + JSONL ledger, 10 unique prompts.
- **[backend/tests/test_guardrails_and_tasks.py](../backend/tests/test_guardrails_and_tasks.py) (`35` tests):** retry exhaustion & hop cap, non-retryable `401` auth error, invalid env bounds, budget rejection persistence, experiment summary/quality/invalid params/missing key/mock tight `max_tokens`, 4-config sweep, streaming pre-flight `422`/missing key/usage-only final chunk + client close/empty quarantine/cancellation/chunk cap/timeout log, known vs unknown pricing, invalid pricing JSON, 20-thread concurrent JSONL writes, secret redaction, legacy SQLite migration, ledger summary/export, unwritable ledger failure, policy word boundaries/invalid override/evaluation table, empty/oversized/`choices=[]` quarantine, structured JSON validation, rate limiter `429`, repo secret scan + `.gitignore`, SPA traversal & missing-API `404`.
- **Not applicable (no tool-calling implementation):** parallel tool calls, unknown tool names, malformed tool arguments, tool execution exceptions.

### Automated Results vs Manual / Runtime Checks
| Category | Command / Target | Observed Result |
| --- | --- | --- |
| Automated pytest | `backend\.venv\Scripts\python.exe -m pytest -q` | **`45 passed, 1 warning`** in `21.49s` |
| Automated TypeScript | `npx tsc --noEmit --strict` | **`0` errors** |
| Automated Vite build | `npm run build` | **Passed** (`5.91s`) |
| Automated Python lint | `python -m ruff check` | **`4` intentional notices** (`3` `BLE001` boundaries, `1` `TRY004` API contract) |
| Automated CI/CD | GitHub Actions run [`52737388519`](https://github.com/pavan2002-veeraveni/openAI-models-in-code/actions/runs/52737388519) (`3b1cacd`) | **`success`** (all 4 jobs + GHCR publish) |
| Live Docker probe | `http://localhost:8013` (`model-lab`) | **`healthy`**, `GET /` → `200`, `GET /api/health` → `ok` |
| Live Vercel probe | `https://openai-models-in-code.vercel.app` | **`READY`**, all 8 probed endpoints passed; only expected smoke-test `503` in error logs |
| Real OpenAI live API call | `--mode live` | **Not run** (no `OPENAI_API_KEY`) |

Saved verification note: [docs/verification.txt](verification.txt). Note that raw line-by-line `pytest -v` output is not stored as a separate `.txt` artifact; only the summary and generated harness report are committed.

---

## 11. Results and Evidence

All numerical values below come verbatim from [docs/evidence/task-verification-report.md](evidence/task-verification-report.md) (**SIMULATED / MOCK MODE**):

- **Task 2 — 10-prompt parameter sweep:** `baseline` (`temp=0.4, top_p=1.0, max=300`): `10/10`, `101.6` avg chars, `160/258` tokens, `8.0 ms` avg; `low-temp` (`0.0`): `101.6` chars, `160/258` tokens; `high-temp` (`1.2, top_p=0.9`): `102.6` chars, `160/260` tokens; `tight-max-tokens` (`max=12`): `48.0` avg chars, `160/120` tokens.
- **Task 3 — Real FastAPI SSE generator:** `10` `chunk` events emitted; mid-stream `asyncio.CancelledError` persisted as `status="cancelled"`: `True`.
- **Task 4 — Usage ledger summary:** `72` records (`72` mock, `0` live), `1128 / 1672` tokens (in/out), `known_cost_usd: 0.0`, `unknown_cost_calls: 72`.
- **Task 5 — Model policy comparison:** `mini`: `10/0` (`100%` mini), `160/250` tokens; `frontier`: `0/10` (`0%` mini), `160/260` tokens; `auto`: `8/2` (`80%` mini), `160/250` tokens; all `100%` mock check pass rate, `8.0 ms` avg.
- **Guardrail trace evidence ([guardrail-logs.jsonl](evidence/guardrail-logs.jsonl)):** `11` structured JSON events (`budget_rejected`, `model_call_succeeded`, `model_hop_limit_reached`, `model_retry`, `model_timeout`, `output_quarantined`); `0` secret-hygiene findings.
- **Not collected:** Live OpenAI API latency percentiles, real sampling variance, real cost totals, real streaming TTFT, and failure rates under production traffic.

---

## 12. Limitations and Improvements

Ordered by importance:
1. **No live OpenAI API evidence (external blocker):** Configure `OPENAI_API_KEY` and `OPENAI_PRICING_JSON`, run `python -m scripts.verify_tasks --mode live`, and archive sanitized live results separately from mock evidence.
2. **Ephemeral serverless persistence on Vercel:** SQLite and `usage.jsonl` reside in `/tmp/model-lab-data/` on Vercel Functions and reset on cold starts; add a durable database (e.g., PostgreSQL) and object-storage export for production durability.
3. **In-memory rate limiter:** `SlidingWindowRateLimiter` is per-process; move to a shared store (e.g., Redis) for multi-instance deployments.
4. **Heuristic token estimation:** `len(text) + 3 // 4` approximates tokens; integrate `tiktoken` or provider usage accounting for exact pre-flight budgets.
5. **Version-range dependency manifests:** Pin exact versions via a lockfile (e.g., `pip-compile` / `uv.lock`) for fully deterministic Python installs.
6. **Raw `pytest` log artifact & screenshots:** Save verbatim `pytest -v` output and add sanitized UI screenshots to `docs/evidence/` if required by an examiner.
7. **GitHub Actions Node 20 deprecation warnings:** Upgrade `actions/checkout`, `setup-python`, `setup-node`, and `upload-artifact` when v5/v6 Node 24-native versions are adopted.
8. **Optional Stretch Task:** Integrate `core.py` into the Topic 1 agent loop if that repository is added.

---

## 13. Reflection

This project was approached incrementally around a single principle: every Topic 13 claim should be backed by runnable code, observable logs, and honest evidence rather than simulated happy paths. Separating domain safety and provider orchestration in `backend/app/core.py` from the FastAPI transport layer in `backend/app/main.py` made it straightforward to enforce shared guardrails across completion, experiment, and streaming endpoints while keeping every behavior deterministically testable without credentials.

The most valuable findings came from adversarial testing rather than manual inspection. Expanding the baseline 10 tests to 45 caught that the original model policy routed all 10 benchmark prompts to `gpt-4o-mini` because the word `compare` did not appear literally in the comparison prompt text. Adding semantic markers and task-type routing corrected this to an 80/20 mini-to-frontier split. Testing on Windows also uncovered unclosed SQLite connections causing `WinError 32` cleanup failures, fixed deterministically with `contextlib.closing`. On the frontend, removing `any` types and adding `extractDetail()` prevented `[object Object]` error messages on Pydantic validation arrays, while desktop typography scaling made the console readable without distorting the controls grid.

CI/CD and deployment surfaced their own real-world lessons: GitHub Actions rejected `runner.temp` inside job-level `env:` until it was moved to step scope, and Vercel Services cleanly bundled the Vite frontend and FastAPI backend once serverless storage defaulted to `/tmp/model-lab-data/`.

The primary remaining limitation is external: no `OPENAI_API_KEY` or verified pricing table was available, so all saved measurements remain explicitly labeled as mock/simulated rather than live model evaluations. That distinction mattered throughout the build — keeping unknown prices as `null` and mock rows marked `is_mock: true` preserves auditability for any reviewer. Looking ahead, capturing live OpenAI runs with verified pricing, migrating serverless storage to managed PostgreSQL, replacing the char/4 token heuristic with `tiktoken`, locking Python dependencies with exact pins, and moving rate limiting to a shared store are the highest-value steps to take this from an assessment console to a durable production service.

---

## 14. Submission Checklist

| Item | Status | Evidence / Note |
| --- | --- | --- |
| Source code (`backend/`, `frontend/`) | ✅ Verified | Tracked on `main` (`3b1cacd`) |
| Dependency manifests | ⚠️ Partial | `frontend/package-lock.json` exact-locked; `backend/requirements.txt` uses bounded version ranges |
| Automated tests (`45` passing) | ✅ Verified | `test_api.py`, `test_core.py`, `test_guardrails_and_tasks.py` |
| Sanitized structured traces | ✅ Verified | [docs/evidence/guardrail-logs.jsonl](evidence/guardrail-logs.jsonl) |
| README & technical documentation | ✅ Verified | [README.md](../README.md) + `docs/01..06` + `docs/PROJECT-DOCUMENT.md` |
| Docker & CI/CD pipeline | ✅ Verified | [Dockerfile](../Dockerfile) + run [`52737388519`](https://github.com/pavan2002-veeraveni/openAI-models-in-code/actions/runs/52737388519) (`success`) |
| Public GitHub repository | ✅ Verified | https://github.com/pavan2002-veeraveni/openAI-models-in-code |
| Live hosted deployment | ✅ Verified | https://openai-models-in-code.vercel.app (`READY`, mock mode default) |
| Live OpenAI API evidence | ⏳ Externally blocked | Requires `OPENAI_API_KEY` and verified `OPENAI_PRICING_JSON` |
| Committed UI screenshots | ⏳ Not added | No image files stored in repository |
| Loom / YouTube video demo | ⏳ Pending | Not present or verified |
| Topic 1 Stretch Task integration | ⏳ Externally blocked | Separate Topic 1 repo not in workspace |

---

## Assessor-Facing Summary
**What works:** All five Topic 13 tasks (client wrapper, 10-prompt parameters + 4-config sweep, SSE streaming + cancellation, WAL SQLite + append-only JSONL ledger, and mini/frontier routing policy), all six guardrails, strict TypeScript 5-tab UI, multi-stage Docker container (`http://localhost:8013`), GitHub Actions CI/CD + GHCR publishing, and Vercel Services deployment (`https://openai-models-in-code.vercel.app`).  
**What was verified:** `45/45` offline `pytest` tests passing, `tsc --noEmit --strict` with `0` errors, `npm run build` green, `11` sanitized guardrail log events, `0` secret-scan findings, 5 consecutive passing GitHub Actions runs on `main`, and live smoke checks on both Docker and Vercel.  
**What remains incomplete:** Live OpenAI API measurements (no key configured), exact Python lockfile pins, committed screenshots, Loom/YouTube demo video, durable cloud database (for Vercel persistence), and Topic 1 Stretch Task integration. Function calling / tool-dispatch loops are intentionally not present because this repository implements Topic 13 rather than a tool-calling agent topic.
