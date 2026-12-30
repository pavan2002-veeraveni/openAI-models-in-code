"""Comprehensive Senior QA test suite covering Topic 13 Tasks 1-5 and all 6 guardrails."""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import APITimeoutError, AuthenticationError

from app import core
from app import main as app_main


@pytest.fixture()
def isolated_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db = tmp_path / "assessment.sqlite3"
    ledger = tmp_path / "usage.jsonl"
    monkeypatch.setenv("ASSESSMENT_DB", str(db))
    monkeypatch.setenv("ASSESSMENT_LEDGER", str(ledger))
    core.init_db(db)
    # Reset rate limiter between tests so burst tests don't affect others.
    app_main._rate_limiter = core.SlidingWindowRateLimiter(max_requests=120, window_seconds=60.0)
    return db, ledger


def _ok_response(text: str = "valid output", in_tokens: int = 10, out_tokens: int = 5):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=in_tokens, completion_tokens=out_tokens),
    )


# ---------------------------------------------------------------------------
# Task 1: Client wrapper (timeouts, retries, caps, budget, structured logs)
# ---------------------------------------------------------------------------

def test_retry_exhaustion_logs_hop_limit_and_persists_failure(isolated_store, caplog):
    db, ledger = isolated_store
    attempts = 0

    def always_timeout(**kwargs):
        nonlocal attempts
        attempts += 1
        raise APITimeoutError(request=None)

    sleeps: list[float] = []
    with caplog.at_level("WARNING", logger="assessment"):
        with pytest.raises(APITimeoutError):
            core.complete(
                [{"role": "user", "content": "trigger timeout"}],
                "gpt-4o-mini",
                "task1",
                call=always_timeout,
                sleep=sleeps.append,
                db_path=db,
                ledger_path=ledger,
            )

    assert attempts == core.MAX_ATTEMPTS
    assert len(sleeps) == core.MAX_ATTEMPTS - 1
    assert any('"event":"model_timeout"' in rec.message for rec in caplog.records)
    assert any('"event":"model_retry"' in rec.message for rec in caplog.records)
    assert any('"event":"model_hop_limit_reached"' in rec.message for rec in caplog.records)

    calls = core.list_calls(db_path=db)
    assert len(calls) == 1
    assert calls[0]["status"] == "failed"
    assert calls[0]["retries"] == core.MAX_ATTEMPTS - 1
    assert calls[0]["error_category"] == "APITimeoutError"
    assert ledger.exists() and len(ledger.read_text(encoding="utf-8").splitlines()) == 1


def test_non_retryable_auth_error_fails_fast_without_retry(isolated_store):
    db, ledger = isolated_store
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx.Response(401, request=req)
    attempts = 0

    def bad_auth(**kwargs):
        nonlocal attempts
        attempts += 1
        raise AuthenticationError("invalid key", response=resp, body=None)

    sleeps: list[float] = []
    with pytest.raises(AuthenticationError):
        core.complete(
            [{"role": "user", "content": "auth fail"}],
            "gpt-4o-mini",
            "task1",
            call=bad_auth,
            sleep=sleeps.append,
            db_path=db,
            ledger_path=ledger,
        )

    assert attempts == 1
    assert sleeps == []
    assert core.list_calls(db_path=db)[0]["error_category"] == "AuthenticationError"


def test_invalid_env_timeout_and_attempts_rejected(monkeypatch):
    monkeypatch.setenv("OPENAI_TIMEOUT_SECONDS", "999")
    with pytest.raises(ValueError, match="OPENAI_TIMEOUT_SECONDS"):
        core.get_timeout_seconds()
    monkeypatch.setenv("OPENAI_TIMEOUT_SECONDS", "not-a-number")
    with pytest.raises(ValueError, match="OPENAI_TIMEOUT_SECONDS"):
        core.get_timeout_seconds()
    monkeypatch.setenv("OPENAI_MAX_ATTEMPTS", "99")
    with pytest.raises(ValueError, match="OPENAI_MAX_ATTEMPTS"):
        core.get_max_attempts()


def test_budget_rejection_logs_and_persists_rejected_record(isolated_store, caplog):
    db, ledger = isolated_store
    with caplog.at_level("WARNING", logger="assessment"):
        with pytest.raises(ValueError, match="Budget rejection"):
            core.complete(
                [{"role": "user", "content": "a" * core.MAX_INPUT_CHARS}],
                "gpt-4o-mini",
                "task1",
                max_tokens=1200,
                call=lambda **kw: _ok_response(),
                db_path=db,
                ledger_path=ledger,
            )

    assert any('"event":"budget_rejected"' in rec.message for rec in caplog.records)
    rec = core.list_calls(db_path=db)[0]
    assert rec["status"] == "rejected"
    assert rec["error_category"] == "BudgetRejection"


# ---------------------------------------------------------------------------
# Task 2: Parameters (10 prompts, summary metrics, quality checks, validation)
# ---------------------------------------------------------------------------

def test_experiment_endpoint_returns_summary_and_quality_without_prompt(isolated_store):
    client = TestClient(app_main.app)
    resp = client.post(
        "/api/experiment",
        json={"model": "auto", "temperature": 0.7, "top_p": 0.9, "max_tokens": 200, "mock": True},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["mode"] == "mock"
    assert data["prompts_defined"] == 10
    assert data["summary"]["completed"] == 10
    assert data["summary"]["failed"] == 0
    assert data["summary"]["quality_pass_rate"] == 1.0
    assert data["summary"]["latency_ms_avg"] is not None
    assert data["summary"]["avg_output_chars"] > 0
    assert data["results"][0]["temperature"] == 0.7
    assert data["results"][0]["top_p"] == 0.9
    assert data["results"][0]["max_tokens"] == 200

    saved = core.list_calls(limit=10)
    assert all(r["temperature"] == 0.7 and r["top_p"] == 0.9 and r["is_mock"] is True for r in saved)


@pytest.mark.parametrize(
    "payload",
    [
        {"temperature": 3.0, "top_p": 1.0, "max_tokens": 100, "mock": True},
        {"temperature": 0.5, "top_p": 0.0, "max_tokens": 100, "mock": True},
        {"temperature": 0.5, "top_p": 1.0, "max_tokens": 9999, "mock": True},
    ],
)
def test_experiment_invalid_parameters_rejected(isolated_store, payload):
    client = TestClient(app_main.app)
    resp = client.post("/api/experiment", json=payload)
    assert resp.status_code == 422


def test_experiment_live_without_key_records_failure_and_stops(isolated_store, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    client = TestClient(app_main.app)
    resp = client.post("/api/experiment", json={"temperature": 0.2, "top_p": 1.0, "max_tokens": 100, "mock": False})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data["results"]) == 1
    assert data["results"][0]["status"] == "failed"
    assert data["summary"]["failed"] == 1


def test_quality_checkers_pass_and_fail_cases():
    assert core.check_prompt_quality("validate", "valid", is_mock=False)["passed"] is True
    assert core.check_prompt_quality("validate", "definitely valid!", is_mock=False)["passed"] is False
    assert core.check_prompt_quality("extract", "The city is Toronto.", is_mock=False)["passed"] is True
    assert core.check_prompt_quality("extract", "Montreal", is_mock=False)["passed"] is False
    assert core.check_prompt_quality("classify", "positive", is_mock=False)["passed"] is True
    assert core.check_prompt_quality("classify", "unknown", is_mock=False)["passed"] is False
    assert core.check_prompt_quality("reason", "There are 5 pens in total.", is_mock=False)["passed"] is True
    assert core.check_prompt_quality("reason", "There are 6 pens.", is_mock=False)["passed"] is False
    assert core.check_prompt_quality("summarize", "", is_mock=False)["passed"] is False


def test_mock_completion_respects_tight_max_tokens():
    res = core.mock_completion(
        [{"role": "user", "content": "x" * 400}],
        "gpt-4o-mini",
        "params",
        max_tokens=10,
    )
    assert res.output_tokens <= 10
    assert len(res.text) <= 40


# ---------------------------------------------------------------------------
# Task 3: Streaming (SSE, usage chunk, cancellation, quarantine, budget, cap)
# ---------------------------------------------------------------------------

def test_stream_pre_flight_budget_rejection_returns_422(isolated_store):
    client = TestClient(app_main.app)
    resp = client.post(
        "/api/stream",
        json={"prompt": "x" * core.MAX_INPUT_CHARS, "max_tokens": 1200, "mock": True},
    )
    assert resp.status_code == 422
    assert "Budget rejection" in resp.json()["detail"]
    assert core.list_calls()[0]["status"] == "rejected"


def test_stream_missing_key_emits_structured_error_and_persists(isolated_store, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    client = TestClient(app_main.app)
    resp = client.post("/api/stream", json={"prompt": "hello", "mock": False})
    assert resp.status_code == 200
    assert '"category": "ConfigurationError"' in resp.text
    assert "OPENAI_API_KEY is not configured" in resp.text
    saved = core.list_calls()[0]
    assert saved["status"] == "failed"
    assert saved["error_category"] == "ConfigurationError"


def test_stream_live_handles_usage_only_chunk_and_closes_client(isolated_store, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-env-value-for-mocked-transport")
    state = {"closed_response": False, "closed_client": False}

    class FakeStream:
        def __init__(self):
            self._items = [
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="Hello "))], usage=None),
                SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="world"))], usage=None),
                # Final usage-only chunk with empty choices list (common with include_usage=True).
                SimpleNamespace(choices=[], usage=SimpleNamespace(prompt_tokens=12, completion_tokens=4)),
            ]

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            for item in self._items:
                yield item

        async def close(self):
            state["closed_response"] = True

    class FakeCompletions:
        async def create(self, **kwargs):
            assert kwargs["stream"] is True
            assert kwargs["stream_options"] == {"include_usage": True}
            return FakeStream()

    class FakeAsyncOpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=FakeCompletions())

        async def close(self):
            state["closed_client"] = True

    monkeypatch.setattr(app_main, "AsyncOpenAI", FakeAsyncOpenAI)
    client = TestClient(app_main.app)
    resp = client.post("/api/stream", json={"prompt": "hi", "mock": False})
    assert resp.status_code == 200
    assert '"type": "done"' in resp.text
    assert '"input_tokens": 12' in resp.text
    assert '"output_tokens": 4' in resp.text
    assert state["closed_response"] is True
    assert state["closed_client"] is True
    saved = core.list_calls()[0]
    assert saved["input_tokens"] == 12 and saved["output_tokens"] == 4 and saved["is_mock"] is False


def test_stream_empty_output_is_quarantined(isolated_store, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-env-value-for-mocked-transport")

    class EmptyStream:
        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="   "))], usage=None)

        async def close(self):
            pass

    class FakeAsyncOpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs):
            return EmptyStream()

        async def close(self):
            pass

    monkeypatch.setattr(app_main, "AsyncOpenAI", FakeAsyncOpenAI)
    client = TestClient(app_main.app)
    resp = client.post("/api/stream", json={"prompt": "hi", "mock": False})
    assert resp.status_code == 200
    assert '"category": "ValidationError"' in resp.text
    saved = core.list_calls()[0]
    assert saved["status"] == "quarantined"
    assert saved["validation_status"] == "quarantined"


def test_stream_cancellation_persists_cancelled_status(isolated_store):
    req = app_main.RunRequest(prompt="one two three four five six", mock=True)

    async def drive_and_cancel():
        response = await app_main.stream(req)
        gen = response.body_iterator
        first = await anext(gen)
        assert "chunk" in first
        with pytest.raises(asyncio.CancelledError):
            await gen.athrow(asyncio.CancelledError())

    asyncio.run(drive_and_cancel())
    saved = core.list_calls()[0]
    assert saved["status"] == "cancelled"
    assert saved["error_category"] == "CancelledError"


def test_stream_chunk_cap_enforced(isolated_store, monkeypatch):
    monkeypatch.setattr(core, "MAX_STREAM_CHUNKS", 2)
    client = TestClient(app_main.app)
    resp = client.post("/api/stream", json={"prompt": "one two three four five six", "mock": True})
    assert resp.status_code == 200
    assert '"type": "error"' in resp.text
    assert core.list_calls()[0]["status"] == "failed"


# ---------------------------------------------------------------------------
# Task 4: Usage ledger (cost catalog, concurrency, redaction, migration, export)
# ---------------------------------------------------------------------------

def test_pricing_catalog_known_vs_unknown_cost(monkeypatch):
    monkeypatch.delenv("OPENAI_PRICING_JSON", raising=False)
    assert core.estimate_cost("gpt-4o-mini", 1000, 1000) is None

    monkeypatch.setenv("OPENAI_PRICING_JSON", json.dumps({"gpt-4o-mini": [0.15, 0.60]}))
    cost = core.estimate_cost("gpt-4o-mini", 1_000_000, 500_000)
    assert cost == pytest.approx(0.45)
    assert core.estimate_cost("unknown-model", 1000, 1000) is None


def test_invalid_pricing_json_rejected(monkeypatch):
    monkeypatch.setenv("OPENAI_PRICING_JSON", '{"gpt-4o-mini": ["bad", 1]}')
    with pytest.raises(ValueError, match="Invalid pricing entry"):
        core.load_pricing_catalog()


def test_concurrent_jsonl_writes_are_valid_and_complete(isolated_store):
    db, ledger = isolated_store

    def write_one(i: int):
        res = core.mock_completion([{"role": "user", "content": f"concurrent-{i}"}], "gpt-4o-mini", "stress")
        core.save_completion(res, "stress", db_path=db, ledger_path=ledger)

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write_one, range(20)))

    lines = ledger.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 20
    ids = {json.loads(line)["id"] for line in lines}
    assert len(ids) == 20
    assert len(core.list_calls(limit=50, db_path=db)) == 20


def test_secret_redaction_in_events_and_ledger(isolated_store, caplog):
    db, ledger = isolated_store
    fake_secret = "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2"
    with caplog.at_level("INFO", logger="assessment"):
        core.emit_event("trace_test", detail=f"leaked {fake_secret}", openai_api_key=fake_secret)
    assert fake_secret not in caplog.text
    assert "[REDACTED_KEY]" in caplog.text

    res = core.Completion(f"echo {fake_secret}", "gpt-4o-mini", 5, 5, 10, 0, "red-1", is_mock=True)
    core.save_completion(res, "test", db_path=db, ledger_path=ledger)
    assert fake_secret not in ledger.read_text(encoding="utf-8")
    assert "[REDACTED_KEY]" in core.list_calls(db_path=db)[0]["result"]


def test_legacy_sqlite_schema_auto_migrates(tmp_path: Path):
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """CREATE TABLE calls (
                id TEXT PRIMARY KEY, created_at TEXT NOT NULL, task TEXT NOT NULL, model TEXT NOT NULL,
                status TEXT NOT NULL, input_tokens INTEGER, output_tokens INTEGER, duration_ms INTEGER NOT NULL,
                estimated_cost REAL, pricing_version TEXT NOT NULL, retries INTEGER NOT NULL DEFAULT 0,
                decision TEXT, result TEXT, error_category TEXT)"""
        )
    core.init_db(db)
    with sqlite3.connect(db) as conn:
        cols = {row[1] for row in conn.execute("PRAGMA table_info(calls)").fetchall()}
    assert {"schema_version", "temperature", "top_p", "max_tokens", "is_mock", "validation_status", "prompt_chars"} <= cols


def test_ledger_summary_and_export_endpoints(isolated_store):
    client = TestClient(app_main.app)
    client.post("/api/complete", json={"prompt": "Hello ledger", "mock": True})
    summary = client.get("/api/ledger/summary")
    assert summary.status_code == 200
    assert summary.json()["total_calls"] == 1
    assert summary.json()["mock_calls"] == 1
    assert summary.json()["unknown_cost_calls"] == 1

    exported = client.get("/api/ledger/export")
    assert exported.status_code == 200
    lines = exported.text.strip().splitlines()
    assert len(lines) == 1
    assert json.loads(lines[0])["schema_version"] == core.SCHEMA_VERSION

    evidence = client.get("/api/status/evidence")
    assert evidence.status_code == 200
    assert evidence.json()["guardrails"]["max_attempts"] == 3


def test_unwritable_ledger_path_raises_error(tmp_path: Path):
    db = tmp_path / "ok.sqlite3"
    bad_ledger = tmp_path / "dir_not_file"
    bad_ledger.mkdir()
    res = core.mock_completion([{"role": "user", "content": "fail ledger"}], "gpt-4o-mini", "ledger")
    with pytest.raises(OSError):
        core.save_completion(res, "ledger", db_path=db, ledger_path=bad_ledger)


# ---------------------------------------------------------------------------
# Task 5: Model policy (routing rules, invalid override, comparative evaluation)
# ---------------------------------------------------------------------------

def test_policy_word_boundary_and_length_threshold():
    assert core.select_model("Say hello")[0] == "gpt-4o-mini"
    assert core.select_model("Compare REST and GraphQL")[0] == "gpt-4o"
    assert core.select_model("x" * (core.COMPLEXITY_CHAR_THRESHOLD + 1))[0] == "gpt-4o"
    assert core.select_model("Say hello", "mini")[0] == "gpt-4o-mini"
    assert core.select_model("Say hello", "frontier")[0] == "gpt-4o"


def test_policy_invalid_override_and_empty_prompt_rejected():
    with pytest.raises(ValueError, match="non-empty"):
        core.select_model("   ")
    with pytest.raises(ValueError, match="Invalid model route override"):
        core.select_model("hello", force="invalid-tier")


def test_policy_evaluate_endpoint_returns_comparative_table(isolated_store):
    client = TestClient(app_main.app)
    resp = client.post("/api/policy/evaluate", json={"temperature": 0.2, "top_p": 1.0, "max_tokens": 200, "mock": True})
    assert resp.status_code == 200
    data = resp.json()
    assert data["prompts_evaluated"] == 10
    by_strategy = {row["strategy"]: row for row in data["strategies"]}
    assert set(by_strategy) == {"mini", "frontier", "auto"}
    assert by_strategy["mini"]["mini_calls"] == 10
    assert by_strategy["frontier"]["frontier_calls"] == 10
    assert by_strategy["auto"]["mini_calls"] + by_strategy["auto"]["frontier_calls"] == 10
    assert by_strategy["auto"]["frontier_calls"] >= 1
    assert len(data["routing_decisions"]) == 10


# ---------------------------------------------------------------------------
# Cross-cutting guardrails (quarantine, structured JSON, rate limit, secret scan)
# ---------------------------------------------------------------------------

def test_output_quarantine_for_empty_and_oversized(isolated_store):
    db, ledger = isolated_store
    with pytest.raises(ValueError, match="validation"):
        core.complete(
            [{"role": "user", "content": "test"}],
            "gpt-4o-mini",
            "quarantine",
            call=lambda **kw: _ok_response(text="   "),
            db_path=db,
            ledger_path=ledger,
        )
    with pytest.raises(ValueError, match="safety limit"):
        core.complete(
            [{"role": "user", "content": "test"}],
            "gpt-4o-mini",
            "quarantine",
            call=lambda **kw: _ok_response(text="a" * (core.MAX_OUTPUT_CHARS + 1)),
            db_path=db,
            ledger_path=ledger,
        )
    statuses = [r["status"] for r in core.list_calls(db_path=db)]
    assert statuses == ["quarantined", "quarantined"]


def test_structured_json_output_validation():
    parsed = core.validate_json_output('{"summary":"ok","confidence":0.9}', required_keys=("summary", "confidence"))
    assert parsed["summary"] == "ok"
    with pytest.raises(ValueError, match="valid JSON"):
        core.validate_json_output("not json")
    with pytest.raises(ValueError, match="missing required key"):
        core.validate_json_output('{"summary":"ok"}', required_keys=("summary", "score"))


def test_rate_limiter_enforces_429(isolated_store):
    app_main._rate_limiter = core.SlidingWindowRateLimiter(max_requests=2, window_seconds=60.0)
    client = TestClient(app_main.app)
    assert client.get("/api/calls").status_code == 200
    assert client.get("/api/calls").status_code == 200
    blocked = client.get("/api/calls")
    assert blocked.status_code == 429
    # Health endpoint stays exempt from rate limiting.
    assert client.get("/api/health").status_code == 200


def test_secret_hygiene_repo_scan_and_gitignore():
    app_root = Path(__file__).resolve().parents[2]
    findings = core.scan_for_secrets(
        [app_root / "backend" / "app", app_root / "backend" / "tests", app_root / "frontend" / "src"],
    )
    assert findings == [], f"Potential secret(s) detected: {findings}"
    gitignore = (app_root / ".gitignore").read_text(encoding="utf-8")
    assert "backend/.env" in gitignore


def test_spa_missing_api_returns_404_and_traversal_blocked(isolated_store):
    client = TestClient(app_main.app)
    assert client.get("/api/does-not-exist").status_code == 404
    traversal = client.get("/../../etc/passwd")
    assert "root:" not in traversal.text


def test_empty_choices_response_is_quarantined(isolated_store):
    db, ledger = isolated_store
    with pytest.raises(ValueError, match="no choices"):
        core.complete(
            [{"role": "user", "content": "empty choices"}],
            "gpt-4o-mini",
            "quarantine",
            call=lambda **kw: SimpleNamespace(choices=[], usage=None),
            db_path=db,
            ledger_path=ledger,
        )
    saved = core.list_calls(db_path=db)[0]
    assert saved["status"] == "quarantined"
    assert saved["error_category"] == "ValidationError"


def test_stream_timeout_logs_model_timeout_event(isolated_store, monkeypatch, caplog):
    monkeypatch.setenv("OPENAI_API_KEY", "dummy-env-value-for-mocked-transport")

    class TimeoutAsyncOpenAI:
        def __init__(self, **kwargs):
            self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

        async def _create(self, **kwargs):
            raise APITimeoutError(request=None)

        async def close(self):
            pass

    monkeypatch.setattr(app_main, "AsyncOpenAI", TimeoutAsyncOpenAI)
    client = TestClient(app_main.app)
    with caplog.at_level("WARNING", logger="assessment"):
        resp = client.post("/api/stream", json={"prompt": "timeout stream", "mock": False})
    assert resp.status_code == 200
    assert '"category": "APITimeoutError"' in resp.text
    assert any('"event":"model_timeout"' in rec.message for rec in caplog.records)
    assert core.list_calls()[0]["error_category"] == "APITimeoutError"


def test_experiment_sweep_endpoint_compares_four_configs(isolated_store):
    client = TestClient(app_main.app)
    resp = client.post("/api/experiment/sweep", json={"mock": True})
    assert resp.status_code == 200
    data = resp.json()
    assert data["prompts_defined"] == 10
    assert len(data["configs"]) == 4
    labels = [c["label"] for c in data["configs"]]
    assert labels == ["baseline", "low-temp", "high-temp", "tight-max-tokens"]
    by_label = {c["label"]: c for c in data["configs"]}
    assert by_label["tight-max-tokens"]["summary"]["avg_output_chars"] < by_label["baseline"]["summary"]["avg_output_chars"]
