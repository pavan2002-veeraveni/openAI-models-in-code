# 03 — Implementation Guide (Tasks 1–5 & Guardrails)

## Task 1 — Resilient OpenAI Client Wrapper
Implemented in [backend/app/core.py](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/backend/app/core.py) (`complete`, `_client`, `transient_error`, `get_timeout_seconds`, `get_max_attempts`):
- **Environment-only API key:** `_client()` reads `OPENAI_API_KEY` via `os.getenv()`. If missing, raises `RuntimeError` surfaced as HTTP `503` with a clear configuration message.
- **Single retry owner:** SDK retries are disabled (`max_retries=0`) so retry counts in logs and ledger are exact and observable.
- **Explicit per-call timeout:** `OPENAI_TIMEOUT_SECONDS` (default `20`, validated within `0.1..120.0`). Emits a `model_timeout` structured event whenever `APITimeoutError` occurs.
- **Bounded exponential backoff:** Retries **only** transient errors (`APITimeoutError`, `APIConnectionError`, `RateLimitError`, `InternalServerError`, or HTTP `429`/`>=500`). Delay is `min(0.8 * (2 ** attempt) + jitter(0..0.15), 3.0)`. Non-retryable errors (e.g., `401 AuthenticationError`) fail immediately on attempt 1.
- **Terminal hop cap:** `OPENAI_MAX_ATTEMPTS` (default `3`, capped at `MAX_HOPS=5`). Exhaustion emits `model_hop_limit_reached` and persists `status="failed"`.

## Task 2 — 10-Prompt Parameter Experiments
Implemented in [core.py](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/backend/app/core.py) (`PROMPTS`, `check_prompt_quality`, `summarize_experiment`) and [main.py](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/backend/app/main.py) (`POST /api/experiment`):
- **Fixed 10-prompt suite:** `summarize`, `rewrite`, `classify`, `extract`, `explain`, `plan`, `compare`, `validate`, `creative`, `reason`.
- **Measured settings & metrics:** Persists `temperature`, `top_p`, `max_tokens`, `input_tokens`, `output_tokens`, `output_chars`, `duration_ms`, and `estimated_cost` for every row and in SQLite/JSONL.
- **Deterministic quality checks:**
  - `validate`: exact match `"valid"`
  - `extract`: contains `"toronto"`
  - `classify`: sentiment keyword (`positive`/`neutral`/`negative`)
  - `reason`: contains `5` or `"five"`
  - `compare`: mentions both `"rest"` and `"graphql"`
  - `plan`: minimum length 20 chars
  - Others: minimum length 10 chars (mock runs explicitly flag `simulated: true`)
- **Aggregate summary:** Returns `completed`, `failed`, `quality_pass_rate`, `latency_ms_min/avg/max`, `avg_output_chars`, token totals, `known_cost_usd`, and `unknown_cost_count`.

## Task 3 — Incremental Streaming & Graceful Cancellation
Implemented in [main.py](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/backend/app/main.py) (`POST /api/stream`) and [ui.tsx](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/frontend/src/ui.tsx):
- **Pre-flight token budget:** Rejects over-budget prompts with HTTP `422` **before** opening the SSE stream.
- **SSE protocol:** Emits `{"type":"chunk","text":...,"index":n}`, `{"type":"done","id":...,"model":...,"chunks":n,"input_tokens":...,"output_tokens":...}`, or `{"type":"error","id":...,"category":...,"message":...}`.
- **Live usage capture:** Requests `stream_options={"include_usage": True}` and guards `if not chunk.choices:` so usage-only final chunks capture real token counts without throwing `IndexError`.
- **Resource cleanup:** Always closes both `response` and `AsyncOpenAI` client in `finally` blocks.
- **Hard chunk cap:** Enforces `MAX_STREAM_CHUNKS = 2000` with `stream_chunk_limit_reached` logging.
- **Cancellation & quarantine:** Browser `AbortController` triggers backend `asyncio.CancelledError`, persisting `status="cancelled"`. Empty/oversized final output is persisted as `status="quarantined"`.
- **UI feedback:** Streaming tab displays live status (`IDLE` / `STREAMING` / `COMPLETED` / `CANCELLED` / `ERROR`) and chunk count.

## Task 4 — Usage & Cost Ledger
Implemented in [core.py](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/backend/app/core.py) (`record_call`, `ledger_summary`, `export_ledger_jsonl`, `load_pricing_catalog`, `estimate_cost`):
- **Dual persistence:** Writes every outcome (`completed`, `failed`, `cancelled`, `rejected`, `quarantined`) to SQLite (WAL mode) and append-only `usage.jsonl`.
- **Honest pricing catalog:** `PRICE_PER_MILLION` is intentionally empty by default (`pricing_version="unconfigured-2026-12"`, `USD`, `per_1M_tokens`). Unknown prices remain `null` / `"unknown"` — never assumed or reported as `$0`. Verified rates can be supplied via `OPENAI_PRICING_JSON`.
- **Inspection & export:** `GET /api/ledger/summary` provides totals and breakdowns; `GET /api/ledger/export` downloads redacted `usage.jsonl` directly from the UI **Export JSONL** button.
- **Concurrency safety:** Protected by `_DB_LOCK` and `_LEDGER_LOCK`, validated with a 20-thread concurrent write test.

## Task 5 — Model Routing Policy
Implemented in [core.py](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/backend/app/core.py) (`select_model`, `evaluate_model_policy`) and [main.py](file:///c:/Users/chinn/Downloads/OpenAI-Models-Assessment-App/OpenAI-Models-Assessment-App/backend/app/main.py) (`POST /api/policy/evaluate`):
- **Configurable model IDs:** `OPENAI_MINI_MODEL` (default `gpt-4o-mini`) and `OPENAI_FRONTIER_MODEL` (default `gpt-4o`).
- **Explicit routing rule:**
  - User override (`mini` / `frontier`) validated strictly (invalid overrides raise `ValueError`).
  - Auto-routes to **frontier** when any of:
    1. `task_type` is in `{"compare", "reason", "debug", "design", "architecture", "analyze"}`,
    2. Prompt length exceeds `COMPLEXITY_CHAR_THRESHOLD` (`700` chars), or
    3. Word-boundary regex matches complexity markers (`architecture`, `compare`, `debug`, `design`, `analyze`, `complex`, `multi-step`, `similarity`, `difference`, `tradeoff`, `trade-off`).
  - Otherwise routes to **mini** with explicit rationale persisted in `decision`.
- **Comparative evaluation:** `evaluate_model_policy()` runs all three strategies (`mini`, `frontier`, `auto`) across the 10-prompt suite and returns side-by-side routing share, token counts, latency, and check pass rate.

## All 6 Required Guardrails

| Guardrail | Implementation | Log Event |
| --- | --- | --- |
| Step / hop limit | `MAX_ATTEMPTS=3` (cap `MAX_HOPS=5`), `MAX_STREAM_CHUNKS=2000` | `model_hop_limit_reached`, `stream_chunk_limit_reached` |
| Timeout | Per-call `OPENAI_TIMEOUT_SECONDS` (`0.1..120.0`, default `20`) | `model_timeout` |
| Retry | Exponential backoff + jitter, transient errors only | `model_retry` |
| Token budget | Shared `enforce_budget()` (`12,000` chars, `1,200` out, `4,000` total est. tokens) | `budget_rejected` |
| Validation & quarantine | `validate_output()` (`1..50,000` chars) + `validate_json_output()` | `output_quarantined` |
| Secret hygiene | Env-only key, `redact_secrets()`, `scan_for_secrets()`, CI regex scan | Redacts `sk-...` to `[REDACTED_KEY]` |

## Environment Variable Reference

| Variable | Default | Purpose |
| --- | --- | --- |
| `OPENAI_API_KEY` | *(unset)* | Backend-only OpenAI credential required for live calls |
| `OPENAI_MINI_MODEL` | `gpt-4o-mini` | Model ID for simple tasks |
| `OPENAI_FRONTIER_MODEL` | `gpt-4o` | Model ID for complex tasks |
| `OPENAI_TIMEOUT_SECONDS` | `20` | Per-call timeout in seconds (`0.1..120`) |
| `OPENAI_MAX_ATTEMPTS` | `3` | Max retry attempts per call (`1..5`) |
| `OPENAI_PRICING_JSON` | *(empty)* | Optional JSON map `{"model":[in_usd,out_usd]}` per 1M tokens |
| `OPENAI_PRICING_VERSION` | `unconfigured-2026-12` | Version label written into ledger records |
| `ASSESSMENT_DB` | `data/assessment.sqlite3` | SQLite database path |
| `ASSESSMENT_LEDGER` | `data/usage.jsonl` | Append-only JSONL ledger path |
| `CORS_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Comma-separated allowed browser origins |
| `RATE_LIMIT_PER_MIN` | `120` | Per-client sliding-window limit on `/api/*` |
| `LOG_LEVEL` | `INFO` | Python logging level |
| `FRONTEND_DIST` | `frontend/dist` (auto) | Directory of built SPA served by FastAPI when present |
| `VITE_API_URL` | `http://localhost:8000` (dev) / `""` (Docker) | Frontend API base URL (build-time) |
