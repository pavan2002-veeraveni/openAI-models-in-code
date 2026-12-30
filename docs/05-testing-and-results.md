# 05 — Testing, Verification & Results

## Test Strategy
- **Deterministic & offline:** All `45` automated tests run with zero network calls and zero API credentials, using mocks and isolated temp SQLite/JSONL paths (`isolated_store` fixture).
- **Both paths covered:** Every Topic 13 task (Tasks 1–5) and every guardrail has explicit **success** and **failure** tests.
- **Multi-layer verification:**
  1. Unit tests (`core.py` logic, guardrails, ledger, policy, redaction)
  2. API integration tests (`main.py` REST + SSE + rate limiting + SPA safety)
  3. CLI task/guardrail evidence harness (`backend/scripts/verify_tasks.py`)
  4. Frontend strict type-check & bundle build (`tsc -b && vite build`)
  5. Live Docker container smoke test (end-to-end against rebuilt image)

---

## Full Automated Test Catalog (45 Tests)

### Baseline Suite (`test_api.py` — 4 tests, `test_core.py` — 6 tests)
| File | Test | Covers |
| --- | --- | --- |
| `test_api.py` | `test_health_and_mock_completion` | `/api/health` + mock `/api/complete` |
| `test_api.py` | `test_live_request_without_key_is_clear` | Missing `OPENAI_API_KEY` returns `503` |
| `test_api.py` | `test_experiment_returns_ten_rows` | `/api/experiment` returns 10 rows |
| `test_api.py` | `test_stream_mock_emits_chunks` | `/api/stream` emits SSE `chunk` and `done` |
| `test_core.py` | `test_complete_success_and_retry` | Transient retry + backoff recovery |
| `test_core.py` | `test_complete_failure_and_validation` | Non-transient error + empty output validation |
| `test_core.py` | `test_budget_rejection` | Combined 4,000-token budget enforcement |
| `test_core.py` | `test_model_policy` | Short → mini, complex → frontier, explicit override |
| `test_core.py` | `test_db_and_jsonl_ledger` | SQLite + JSONL persistence, `estimated_cost: null` |
| `test_core.py` | `test_parameter_prompt_set_has_ten` | 10 unique fixed prompt IDs |

### Comprehensive QA Suite (`test_guardrails_and_tasks.py` — 35 tests)
| Area | Tests |
| --- | --- |
| **Task 1 — Client Wrapper** | `test_retry_exhaustion_logs_hop_limit_and_persists_failure`, `test_non_retryable_auth_error_fails_fast_without_retry`, `test_invalid_env_timeout_and_attempts_rejected`, `test_budget_rejection_logs_and_persists_rejected_record` |
| **Task 2 — Parameters** | `test_experiment_endpoint_returns_summary_and_quality_without_prompt`, `test_experiment_invalid_parameters_rejected` (3 parametrized cases: `temp=3.0`, `top_p=0.0`, `max_tokens=9999`), `test_experiment_live_without_key_records_failure_and_stops`, `test_quality_checkers_pass_and_fail_cases`, `test_mock_completion_respects_tight_max_tokens` |
| **Task 3 — Streaming** | `test_stream_pre_flight_budget_rejection_returns_422`, `test_stream_missing_key_emits_structured_error_and_persists`, `test_stream_live_handles_usage_only_chunk_and_closes_client`, `test_stream_empty_output_is_quarantined`, `test_stream_cancellation_persists_cancelled_status`, `test_stream_chunk_cap_enforced` |
| **Task 4 — Usage Ledger** | `test_pricing_catalog_known_vs_unknown_cost`, `test_invalid_pricing_json_rejected`, `test_concurrent_jsonl_writes_are_valid_and_complete`, `test_secret_redaction_in_events_and_ledger`, `test_legacy_sqlite_schema_auto_migrates`, `test_ledger_summary_and_export_endpoints`, `test_unwritable_ledger_path_raises_error` |
| **Task 5 — Model Policy** | `test_policy_word_boundary_and_length_threshold`, `test_policy_invalid_override_and_empty_prompt_rejected`, `test_policy_evaluate_endpoint_returns_comparative_table` |
| **Cross-Cutting Guardrails** | `test_output_quarantine_for_empty_and_oversized`, `test_empty_choices_response_is_quarantined`, `test_stream_timeout_logs_model_timeout_event`, `test_experiment_sweep_endpoint_compares_four_configs`, `test_structured_json_output_validation`, `test_rate_limiter_enforces_429`, `test_secret_hygiene_repo_scan_and_gitignore`, `test_spa_missing_api_returns_404_and_traversal_blocked` |

---

## Verified Execution Results (2026-12-30)

### 1. Backend Compile & Pytest
```text
Command: backend\.venv\Scripts\python.exe -m pytest -v
Result:  45 passed, 1 warning (StarletteDeprecationWarning for httpx/httpx2)
```

### 2. Frontend Build
```text
Command: npm run build (tsc -b && vite build)
Result:  vite v8.4.6 — 2245 modules transformed — built in 2.25s
         dist/index.html (0.41 kB), dist/assets/index-*.css (11.14 kB), dist/assets/index-*.js (247.50 kB)
```

### 3. CLI Evidence Harness (`scripts/verify_tasks.py --mode mock`)
Full generated report: [evidence/task-verification-report.md](evidence/task-verification-report.md)

**Task 2 — 10-Prompt Parameter Sweep (SIMULATED/MOCK):**

| Config | temp | top_p | max_tokens | Completed | Avg Chars | In/Out Tokens | Avg Latency |
| --- | --- | --- | --- | --- | --- | --- | --- |
| baseline | 0.4 | 1.0 | 300 | 10/10 | 101.6 | 160/258 | 8.0 ms |
| low-temp | 0.0 | 1.0 | 300 | 10/10 | 101.6 | 160/258 | 8.0 ms |
| high-temp | 1.2 | 0.9 | 300 | 10/10 | 102.6 | 160/260 | 8.0 ms |
| tight-max-tokens | 0.4 | 1.0 | 12 | 10/10 | 48.0 | 160/120 | 8.0 ms |

**Task 5 — Model Policy Comparison (`mini` vs `frontier` vs `auto`, SIMULATED/MOCK):**

| Strategy | Mini/Frontier | In/Out Tokens | Avg Latency | Check Pass Rate |
| --- | --- | --- | --- | --- |
| mini | 10/0 (100% mini) | 160/250 | 8.0 ms | 100% |
| frontier | 0/10 (0% mini) | 160/260 | 8.0 ms | 100% |
| auto | 8/2 (80% mini) | 160/250 | 8.0 ms | 100% |

**Task 4 — Usage Ledger Summary:** `70` total calls (`70` mock, `0` live), `1120 / 1656` tokens (in/out), `unknown_cost_calls: 70` (pricing unconfigured).

**Guardrail Structured Log Evidence** (from [evidence/guardrail-logs.jsonl](evidence/guardrail-logs.jsonl)):
- `11` JSON events captured: `budget_rejected`, `model_call_succeeded`, `model_hop_limit_reached`, `model_retry`, `model_timeout`, `output_quarantined`.
- Secret hygiene scan across `backend/app`, `backend/tests`, `frontend/src`: **`0` findings**.

Sample lines:
```json
{"event":"model_timeout","task":"guardrail:hop-limit","model":"gpt-4o-mini","attempt":3,"timeout_s":20.0}
{"event":"model_hop_limit_reached","task":"guardrail:hop-limit","model":"gpt-4o-mini","limit":3,"error_category":"APITimeoutError"}
{"event":"budget_rejected","task":"guardrail:budget","model":"gpt-4o-mini","prompt_chars":12000,"max_tokens":1200,"reason":"Budget rejection: estimated input (3000) plus output (1200) exceeds 4000 tokens."}
{"event":"output_quarantined","task":"guardrail:quarantine","model":"gpt-4o-mini","attempt":1,"reason":"Output failed validation: expected non-empty text.","raw_len":3}
```

### 4. Docker Build & End-to-End Smoke Test
```text
docker build -t openai-models-assessment-app:local -f Dockerfile .  -> Succeeded (300MB, non-root uid=10001)
GET  /api/health            -> 200 {"status":"ok","api_key_configured":false,"mock_mode_available":true,"schema_version":1}
GET  /                      -> 200 (Model Lab SPA HTML)
GET  /assets/index-*.js     -> 200
POST /api/complete (mock)   -> 200 gpt-4o-mini is_mock=True
POST /api/complete (live)   -> 503 (OPENAI_API_KEY missing)
POST /api/experiment (mock) -> 200 10/10 completed, avg_chars=97.6
POST /api/policy/evaluate   -> 200 auto: mini=8, frontier=2
GET  /api/ledger/summary    -> 200 totals accurate
GET  /api/ledger/export     -> 200 application/x-ndjson
GET  /api/status/evidence   -> 200 max_attempts=3, timeout=20.0, rate_limit=120
POST /api/stream (mock)     -> 200 SSE chunk + done
POST /api/stream (budget)   -> 422 Budget rejection
```

---

## Topic 13 Defects Caught & Resolved During QA
1. **Model policy routed 10/10 benchmark prompts to `mini` (`0` frontier):** fixed via `HARD_TASK_TYPES` and semantic markers (`similarity`, `difference`, `tradeoff`).
2. **Windows SQLite handle leak (`WinError 32`):** fixed via `contextlib.closing(sqlite3.connect(...))`.
3. **Missing frontend TypeScript types:** added `@types/react`, `@types/react-dom`, and `frontend/src/vite-env.d.ts`.
4. **Streaming gaps:** added pre-stream `422` budget check, `include_usage` + empty `choices` guard, `AsyncOpenAI.close()`, chunk cap, and quarantine/cancel persistence.
5. **Concurrent ledger safety & legacy DB migration:** added `_LEDGER_LOCK`, `_DB_LOCK`, WAL mode, and automatic `ALTER TABLE` migration.

## Known Honest Limitations
- **Live OpenAI benchmarks:** No `OPENAI_API_KEY` was configured during verification; run `python -m scripts.verify_tasks --mode live` with a real key to record live quality/latency/token evidence.
- **Unconfigured pricing:** Model prices remain `null` until verified USD rates are supplied via `OPENAI_PRICING_JSON`.
- **Stretch Task (Topic 1 agent loop):** Requires the separate Topic 1 repository, which is not in this workspace.
