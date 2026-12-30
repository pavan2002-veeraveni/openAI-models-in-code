# 02 — System Design & Architecture

## High-Level Architecture

In local development, Vite runs on `http://localhost:5173` and calls FastAPI on `http://localhost:8000` (via CORS). In Docker, FastAPI serves both the compiled React SPA (`frontend/dist`) and `/api/*` on a single origin (port `8000` inside container, mapped to `http://localhost:8013` on the host), eliminating CORS issues.

```mermaid
flowchart LR
  U[User / Browser] --> FE["React + TypeScript SPA<br/>(frontend/src/ui.tsx)"]
  FE -->|"JSON / SSE"| MW["FastAPI Middleware<br/>(CORS + Rate Limiter)"]
  MW --> API["API Routes<br/>(backend/app/main.py)"]
  API --> BUDGET["enforce_budget()<br/>Size, range & 4,000-tok cap"]
  BUDGET --> POLICY["select_model()<br/>Mini vs Frontier policy"]
  POLICY --> WRAP["OpenAI Adapter / Mock<br/>Timeout + bounded retry"]
  WRAP --> OAI["OpenAI API<br/>(env OPENAI_API_KEY only)"]
  WRAP --> VAL["validate_output() / Quarantine"]
  VAL --> DB[("SQLite (WAL)<br/>assessment.sqlite3")]
  VAL --> JSONL["Append-only Ledger<br/>usage.jsonl"]
  WRAP --> LOG["Structured JSON Logs<br/>(secret-redacted)"]
  DB --> API
```

## End-to-End Request Lifecycle

```mermaid
sequenceDiagram
  actor User
  participant UI as React UI
  participant API as FastAPI Route
  participant Core as core.py
  participant Provider as OpenAI / Mock
  participant Store as SQLite + JSONL

  User->>UI: Submit prompt & settings
  UI->>API: POST /api/complete (or /api/stream)
  API->>Core: select_model(prompt, force, task_type)
  API->>Core: enforce_budget(prompt, temp, top_p, max_tokens)
  alt Over budget or invalid range
    Core->>Store: save_failure(status="rejected")
    Core-->>API: ValueError
    API-->>UI: HTTP 422 JSON error
  else Within budget
    loop Up to MAX_ATTEMPTS (default 3)
      Core->>Provider: Call with explicit timeout
      alt Transient error (timeout / 429 / 5xx)
        Core->>Core: emit model_timeout / model_retry + exp backoff
      else Non-retryable error (401 / 400)
        Core->>Store: save_failure(status="failed")
        API-->>UI: Safe HTTP error / SSE error event
      else Success
        Core->>Core: validate_output()
        alt Invalid (empty or >50,000 chars)
          Core->>Store: save_failure(status="quarantined")
          API-->>UI: ValidationError (raw output withheld)
        else Valid
          Core->>Store: record_call() (locked SQLite + JSONL)
          API-->>UI: Validated output + tokens + latency + cost
        end
      end
    end
  end
```

## Streaming Flow & Cancellation

```mermaid
flowchart TD
  A[POST /api/stream] --> B["select_model() + enforce_budget()"]
  B -- Invalid / Over budget --> C["HTTP 422 + status='rejected'"]
  B -- Valid --> D["Open SSE StreamingResponse"]
  D --> E["stream_options: include_usage=True"]
  E --> F{For each chunk}
  F -- "chunk.choices empty (usage-only)" --> G[Record prompt/completion tokens]
  F -- "delta.content present" --> H{chunks <= MAX_STREAM_CHUNKS?}
  H -- No --> I["Emit stream_chunk_limit_reached + SSE error"]
  H -- Yes --> J["Emit SSE chunk event"]
  G --> K[Close stream + close AsyncOpenAI client]
  J --> F
  F -- CancelledError --> L["Persist status='cancelled' + close client"]
  K --> M{validate_output()}
  M -- Invalid --> N["Persist status='quarantined' + SSE error"]
  M -- Valid --> O["Persist completed + emit SSE done"]
```

## REST & SSE API Contract

| Method | Endpoint | Purpose | Request Body | Key Response Codes |
| --- | --- | --- | --- | --- |
| `GET` | `/api/health` | Liveness & config readiness (exempt from rate limit) | — | `200` |
| `GET` | `/api/calls?limit=100` | Recent call records (`1..500`) | — | `200`, `422` |
| `GET` | `/api/ledger/summary` | Aggregate counts, tokens, mock/live split, cost status | — | `200` |
| `GET` | `/api/ledger/export?limit=500` | Download redacted append-only `usage.jsonl` (`application/x-ndjson`) | — | `200`, `422` |
| `GET` | `/api/status/evidence` | Active model IDs, guardrail limits, pricing catalog, ledger summary | — | `200` |
| `POST` | `/api/complete` | Single completion (mock or live) | `RunRequest` | `200`, `422`, `429`, `502`, `503` |
| `POST` | `/api/experiment` | Run fixed 10-prompt experiment + summary + quality checks | `ExperimentRequest` | `200`, `422`, `429` |
| `POST` | `/api/experiment/sweep` | Run 4-config parameter sweep (`baseline`, `low-temp`, `high-temp`, `tight-max-tokens`) | `PolicyEvalRequest` | `200`, `422`, `429` |
| `POST` | `/api/policy/evaluate` | Compare `mini`, `frontier`, and `auto` on the 10-prompt set | `PolicyEvalRequest` | `200`, `422`, `429` |
| `POST` | `/api/stream` | SSE token-by-token streaming with cancel & usage capture | `RunRequest` | `200` (SSE), `422`, `429` |

### Request Schemas
- **`RunRequest`**: `prompt` (`1..12000` chars), `model` (`"auto" | "mini" | "frontier"`), `temperature` (`0..2`), `top_p` (`>0..1`), `max_tokens` (`1..1200`), `mock` (`bool`).
- **`ExperimentRequest`**: same fields as `RunRequest`, except `prompt` is optional (`None` default) because the server executes the fixed 10-prompt suite.
- **`PolicyEvalRequest`**: `temperature`, `top_p`, `max_tokens`, `mock` (default `true`).

## Persistence Schemas

### SQLite Table: `calls` (`ASSESSMENT_DB`)
Configured with `PRAGMA journal_mode=WAL`, `timeout=10.0`, thread lock (`_DB_LOCK`), deterministic handle closing (`contextlib.closing`), and automatic `ALTER TABLE` migration for legacy databases.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | `TEXT PRIMARY KEY` | UUID call identifier |
| `created_at` | `TEXT NOT NULL` | UTC ISO-8601 timestamp |
| `task` | `TEXT NOT NULL` | `playground`, `experiment`, `stream`, `policy:<strategy>`, etc. |
| `model` | `TEXT NOT NULL` | Selected model ID (e.g., `gpt-4o-mini`, `gpt-4o`) |
| `status` | `TEXT NOT NULL` | `completed`, `failed`, `cancelled`, `rejected`, `quarantined` |
| `input_tokens` | `INTEGER` | Prompt tokens (`NULL` when unknown) |
| `output_tokens` | `INTEGER` | Completion tokens (`NULL` when unknown) |
| `duration_ms` | `INTEGER NOT NULL` | Elapsed milliseconds |
| `estimated_cost` | `REAL` | USD cost or `NULL` when unpriced |
| `pricing_version` | `TEXT NOT NULL` | Pricing catalog version identifier |
| `retries` | `INTEGER NOT NULL DEFAULT 0` | Retry count before final outcome |
| `decision` | `TEXT` | Routing rationale |
| `result` | `TEXT` | Secret-redacted validated text (`NULL` on failure/quarantine) |
| `error_category` | `TEXT` | Exception/failure class name (no secrets) |
| `schema_version` | `INTEGER NOT NULL DEFAULT 1` | Record schema version |
| `temperature` | `REAL` | Sampling setting used |
| `top_p` | `REAL` | Nucleus sampling setting used |
| `max_tokens` | `INTEGER` | Output token cap used |
| `is_mock` | `INTEGER NOT NULL DEFAULT 0` | `1` for mock/simulated calls, `0` for live calls |
| `validation_status` | `TEXT` | `valid`, `quarantined`, `rejected`, `cancelled`, `failed` |
| `prompt_chars` | `INTEGER` | Input character count |

### Append-Only Ledger (`usage.jsonl`, `ASSESSMENT_LEDGER`)
One compact JSON object per line, flushed under `_LEDGER_LOCK`, containing the same fields as SQLite with `is_mock` serialized as JSON boolean and all string fields passed through `redact_secrets()`.

## Security & Robustness Design
- **Secrets:** `OPENAI_API_KEY` read solely from backend environment. Never returned to UI, never baked into Docker, redacted from logs/DB/JSONL via regex `sk-[A-Za-z0-9_-]{20,}`.
- **Non-root container:** Runs as UID/GID `10001` (`appuser`) with writable volume mounted only at `/app/data`.
- **Path-traversal safety:** SPA static route verifies `candidate.resolve().is_relative_to(_static_dir)` and returns `404` for unknown `/api/*` paths.
- **Rate limiting:** In-memory sliding window (`RATE_LIMIT_PER_MIN`, default `120` req/min per client IP; `/api/health` exempt).
