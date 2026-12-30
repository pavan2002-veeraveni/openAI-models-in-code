"""Core services for the Topic 13 OpenAI assessment console."""
from __future__ import annotations

import json
import logging
import os
import random
import re
import sqlite3
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    InternalServerError,
    OpenAI,
    RateLimitError,
)

log = logging.getLogger("assessment")

SCHEMA_VERSION = 1
MAX_ATTEMPTS = 3
MAX_HOPS = 5
MAX_INPUT_CHARS = 12000
MAX_OUTPUT_TOKENS = 1200
MAX_TOTAL_ESTIMATED_TOKENS = 4000
MAX_OUTPUT_CHARS = 50000
MAX_STREAM_CHUNKS = 2000
MIN_TIMEOUT_SECONDS = 0.1
MAX_TIMEOUT_SECONDS = 120.0
COMPLEXITY_CHAR_THRESHOLD = 700
PRICING_VERSION = "unconfigured-2026-12"
PRICING_CURRENCY = "USD"
PRICING_UNIT = "per_1M_tokens"

# Intentionally empty by default: configure verified per-million-token prices before showing a cost.
# Optional override via OPENAI_PRICING_JSON='{"gpt-4o-mini":[0.15,0.60]}'.
PRICE_PER_MILLION: dict[str, tuple[float, float]] = {}

_DEFAULT_DATA_DIR = Path("/tmp/model-lab-data") if os.getenv("VERCEL") else Path("data")
DB_PATH = Path(os.getenv("ASSESSMENT_DB", str(_DEFAULT_DATA_DIR / "assessment.sqlite3")))
LEDGER_PATH = Path(os.getenv("ASSESSMENT_LEDGER", str(_DEFAULT_DATA_DIR / "usage.jsonl")))

HARD_MARKERS = ("architecture", "compare", "debug", "design", "analyze", "complex", "multi-step", "similarity", "difference", "tradeoff", "trade-off")
HARD_TASK_TYPES = {"compare", "reason", "debug", "design", "architecture", "analyze"}
_HARD_MARKER_RE = re.compile(r"\b(?:" + "|".join(re.escape(m) for m in HARD_MARKERS) + r")\b", re.IGNORECASE)
_SECRET_RE = re.compile(r"sk-[A-Za-z0-9_-]{20,}")

_LEDGER_LOCK = threading.Lock()
_DB_LOCK = threading.Lock()

_CALL_COLUMNS: tuple[tuple[str, str], ...] = (
    ("id", "TEXT PRIMARY KEY"),
    ("created_at", "TEXT NOT NULL"),
    ("task", "TEXT NOT NULL"),
    ("model", "TEXT NOT NULL"),
    ("status", "TEXT NOT NULL"),
    ("input_tokens", "INTEGER"),
    ("output_tokens", "INTEGER"),
    ("duration_ms", "INTEGER NOT NULL"),
    ("estimated_cost", "REAL"),
    ("pricing_version", "TEXT NOT NULL"),
    ("retries", "INTEGER NOT NULL DEFAULT 0"),
    ("decision", "TEXT"),
    ("result", "TEXT"),
    ("error_category", "TEXT"),
    ("schema_version", "INTEGER NOT NULL DEFAULT 1"),
    ("temperature", "REAL"),
    ("top_p", "REAL"),
    ("max_tokens", "INTEGER"),
    ("is_mock", "INTEGER NOT NULL DEFAULT 0"),
    ("validation_status", "TEXT"),
    ("prompt_chars", "INTEGER"),
)


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def redact_secrets(text: str | None) -> str | None:
    if text is None:
        return None
    return _SECRET_RE.sub("[REDACTED_KEY]", text)


def _sanitize_value(value: Any) -> Any:
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: _sanitize_value(v) for k, v in value.items() if "api_key" not in k.lower()}
    if isinstance(value, list):
        return [_sanitize_value(v) for v in value]
    return value


def emit_event(event: str, level: int = logging.INFO, **fields: Any) -> dict[str, Any]:
    """Emit a structured JSON log event without secrets or full raw prompts."""
    payload = {"ts": now_iso(), "event": event, **_sanitize_value(fields)}
    log.log(level, "%s", json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    return payload


def get_timeout_seconds() -> float:
    raw = os.getenv("OPENAI_TIMEOUT_SECONDS", "20")
    try:
        timeout = float(raw)
    except ValueError as exc:
        raise ValueError(f"OPENAI_TIMEOUT_SECONDS must be a number, got {raw!r}.") from exc
    if not (MIN_TIMEOUT_SECONDS <= timeout <= MAX_TIMEOUT_SECONDS):
        raise ValueError(
            f"OPENAI_TIMEOUT_SECONDS must be between {MIN_TIMEOUT_SECONDS} and {MAX_TIMEOUT_SECONDS}."
        )
    return timeout


def get_max_attempts() -> int:
    raw = os.getenv("OPENAI_MAX_ATTEMPTS", str(MAX_ATTEMPTS))
    try:
        attempts = int(raw)
    except ValueError as exc:
        raise ValueError(f"OPENAI_MAX_ATTEMPTS must be an integer, got {raw!r}.") from exc
    if not (1 <= attempts <= MAX_HOPS):
        raise ValueError(f"OPENAI_MAX_ATTEMPTS must be between 1 and {MAX_HOPS}.")
    return attempts


def load_pricing_catalog() -> dict[str, tuple[float, float]]:
    """Return configured pricing catalog; never fabricates unknown prices."""
    catalog = dict(PRICE_PER_MILLION)
    raw = os.getenv("OPENAI_PRICING_JSON", "").strip()
    if raw:
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("OPENAI_PRICING_JSON must be a JSON object mapping model -> [input, output].")
        for model_name, rates in parsed.items():
            if (
                not isinstance(rates, list)
                or len(rates) != 2
                or not all(isinstance(v, (int, float)) and v >= 0 for v in rates)
            ):
                raise ValueError(f"Invalid pricing entry for {model_name!r}: expected [in_rate, out_rate].")
            catalog[str(model_name)] = (float(rates[0]), float(rates[1]))
    return catalog


def pricing_metadata() -> dict[str, Any]:
    catalog = load_pricing_catalog()
    version = os.getenv("OPENAI_PRICING_VERSION", PRICING_VERSION)
    if os.getenv("OPENAI_PRICING_JSON", "").strip() and version == PRICING_VERSION:
        version = "env-configured"
    return {
        "pricing_version": version,
        "currency": PRICING_CURRENCY,
        "unit": PRICING_UNIT,
        "configured_models": sorted(catalog.keys()),
    }


def _resolve_db_path(path: Path | None = None) -> Path:
    return path if path is not None else Path(os.getenv("ASSESSMENT_DB", str(DB_PATH)))


def _resolve_ledger_path(path: Path | None = None) -> Path:
    return path if path is not None else Path(os.getenv("ASSESSMENT_LEDGER", str(LEDGER_PATH)))


def init_db(path: Path | None = None) -> None:
    target = _resolve_db_path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    col_defs = ", ".join(f"{name} {dtype}" for name, dtype in _CALL_COLUMNS)
    with _DB_LOCK, closing(sqlite3.connect(target, timeout=10.0)) as db, db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(f"CREATE TABLE IF NOT EXISTS calls ({col_defs})")
        existing = {row[1] for row in db.execute("PRAGMA table_info(calls)").fetchall()}
        for name, dtype in _CALL_COLUMNS:
            if name not in existing:
                db.execute(f"ALTER TABLE calls ADD COLUMN {name} {dtype}")


def token_estimate(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


def estimate_cost(
    model: str,
    prompt_tokens: int | None,
    completion_tokens: int | None,
    catalog: dict[str, tuple[float, float]] | None = None,
) -> float | None:
    prices = (catalog if catalog is not None else load_pricing_catalog()).get(model)
    if prices is None or prompt_tokens is None or completion_tokens is None:
        return None
    return round((prompt_tokens * prices[0] + completion_tokens * prices[1]) / 1_000_000, 8)


def record_call(
    record: dict[str, Any],
    db_path: Path | None = None,
    ledger_path: Path | None = None,
) -> None:
    target_db = _resolve_db_path(db_path)
    target_ledger = _resolve_ledger_path(ledger_path)
    safe_record = _sanitize_value(record)
    init_db(target_db)
    col_names = [name for name, _ in _CALL_COLUMNS]
    placeholders = ",".join("?" for _ in col_names)
    values = [
        int(bool(safe_record.get("is_mock", False))) if name == "is_mock" else safe_record.get(name)
        for name in col_names
    ]
    if safe_record.get("schema_version") is None:
        values[col_names.index("schema_version")] = SCHEMA_VERSION

    with _DB_LOCK, closing(sqlite3.connect(target_db, timeout=10.0)) as db, db:
        db.execute(
            f"INSERT OR REPLACE INTO calls ({','.join(col_names)}) VALUES ({placeholders})",
            tuple(values),
        )

    target_ledger.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(safe_record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _LEDGER_LOCK, target_ledger.open("a", encoding="utf-8") as ledger:
        ledger.write(line)
        ledger.flush()


def list_calls(limit: int = 100, db_path: Path | None = None) -> list[dict[str, Any]]:
    target_db = _resolve_db_path(db_path)
    init_db(target_db)
    safe_limit = min(max(limit, 1), 500)
    with _DB_LOCK, closing(sqlite3.connect(target_db, timeout=10.0)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT * FROM calls ORDER BY created_at DESC LIMIT ?", (safe_limit,)).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["is_mock"] = bool(item.get("is_mock", 0))
        out.append(item)
    return out


def ledger_summary(db_path: Path | None = None) -> dict[str, Any]:
    rows = list_calls(limit=500, db_path=db_path)
    by_status: dict[str, int] = {}
    by_model: dict[str, int] = {}
    by_task: dict[str, int] = {}
    known_cost = 0.0
    unknown_cost_calls = 0
    total_in = 0
    total_out = 0
    mock_calls = 0
    live_calls = 0
    for row in rows:
        status = str(row.get("status") or "unknown")
        by_status[status] = by_status.get(status, 0) + 1
        model = str(row.get("model") or "unknown")
        by_model[model] = by_model.get(model, 0) + 1
        task = str(row.get("task") or "unknown")
        by_task[task] = by_task.get(task, 0) + 1
        if row.get("is_mock"):
            mock_calls += 1
        else:
            live_calls += 1
        total_in += row.get("input_tokens") or 0
        total_out += row.get("output_tokens") or 0
        cost = row.get("estimated_cost")
        if cost is None:
            unknown_cost_calls += 1
        else:
            known_cost += float(cost)
    return {
        "total_calls": len(rows),
        "mock_calls": mock_calls,
        "live_calls": live_calls,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "known_cost_usd": round(known_cost, 8),
        "unknown_cost_calls": unknown_cost_calls,
        "by_status": by_status,
        "by_model": by_model,
        "by_task": by_task,
        "pricing": pricing_metadata(),
    }


def export_ledger_jsonl(limit: int = 500, ledger_path: Path | None = None) -> str:
    target = _resolve_ledger_path(ledger_path)
    if not target.is_file():
        return ""
    safe_limit = min(max(limit, 1), 2000)
    with _LEDGER_LOCK:
        lines = target.read_text(encoding="utf-8").splitlines()
    return "\n".join(redact_secrets(line) or "" for line in lines[-safe_limit:]) + ("\n" if lines else "")


def model_config() -> tuple[str, str]:
    return os.getenv("OPENAI_MINI_MODEL", "gpt-4o-mini"), os.getenv("OPENAI_FRONTIER_MODEL", "gpt-4o")


def select_model(task: str, force: str | None = None, task_type: str | None = None) -> tuple[str, str]:
    if not isinstance(task, str) or not task.strip():
        raise ValueError("Task prompt must be non-empty text.")
    if force is not None and force not in {"mini", "frontier", "auto"}:
        raise ValueError(f"Invalid model route override {force!r}; expected 'auto', 'mini', or 'frontier'.")
    mini, frontier = model_config()
    if force in {"mini", "frontier"}:
        return (mini if force == "mini" else frontier), f"User selected {force} model."
    matched = sorted({m.group(0).lower() for m in _HARD_MARKER_RE.finditer(task)})
    hard_type = bool(task_type and task_type.lower() in HARD_TASK_TYPES)
    hard = len(task) > COMPLEXITY_CHAR_THRESHOLD or bool(matched) or hard_type
    if hard:
        reasons = []
        if hard_type and task_type:
            reasons.append(f"task_type={task_type.lower()}")
        if len(task) > COMPLEXITY_CHAR_THRESHOLD:
            reasons.append(f"length>{COMPLEXITY_CHAR_THRESHOLD}")
        if matched:
            reasons.append(f"markers={','.join(matched)}")
        return frontier, f"Complex task ({'; '.join(reasons)}); route to configured frontier model."
    return mini, "Short, straightforward task; route to configured mini model for lower expected cost."


def enforce_budget(
    prompt: str,
    temperature: float = 0.4,
    top_p: float = 1.0,
    max_tokens: int = 500,
    *,
    task: str = "unknown",
    model: str = "unknown",
    call_id: str | None = None,
    record_rejection: bool = False,
    db_path: Path | None = None,
    ledger_path: Path | None = None,
) -> int:
    """Validate input size, sampling ranges, and estimated token budget before calling a model."""
    reason: str | None = None
    if not isinstance(prompt, str) or not prompt.strip():
        reason = "Budget rejection: prompt must contain non-empty text."
    elif len(prompt) > MAX_INPUT_CHARS:
        reason = f"Budget rejection: input has {len(prompt)} characters; maximum is {MAX_INPUT_CHARS}."
    elif not (1 <= max_tokens <= MAX_OUTPUT_TOKENS):
        reason = f"Budget rejection: max_tokens must be between 1 and {MAX_OUTPUT_TOKENS}."
    elif not (0 <= temperature <= 2) or not (0 < top_p <= 1):
        reason = "temperature must be 0..2 and top_p must be greater than 0 and at most 1."
    else:
        estimated_in = token_estimate(prompt)
        if estimated_in + max_tokens > MAX_TOTAL_ESTIMATED_TOKENS:
            reason = (
                f"Budget rejection: estimated input ({estimated_in}) plus output ({max_tokens}) "
                f"exceeds {MAX_TOTAL_ESTIMATED_TOKENS} tokens."
            )
    if reason is not None:
        cid = call_id or str(uuid.uuid4())
        emit_event(
            "budget_rejected",
            level=logging.WARNING,
            call_id=cid,
            task=task,
            model=model,
            prompt_chars=len(prompt) if isinstance(prompt, str) else 0,
            max_tokens=max_tokens,
            reason=reason,
        )
        if record_rejection:
            save_failure(
                cid,
                task,
                model,
                0,
                0,
                "BudgetRejection",
                db_path=db_path,
                ledger_path=ledger_path,
                status="rejected",
                temperature=temperature,
                top_p=top_p,
                max_tokens=max_tokens,
                prompt_chars=len(prompt) if isinstance(prompt, str) else 0,
                validation_status="rejected",
            )
        raise ValueError(reason)
    return token_estimate(prompt)


def validate_output(content: Any, min_chars: int = 1) -> str:
    if not isinstance(content, str) or len(content.strip()) < min_chars:
        raise ValueError("Output failed validation: expected non-empty text.")
    if len(content) > MAX_OUTPUT_CHARS:
        raise ValueError(f"Output failed validation: response exceeded the {MAX_OUTPUT_CHARS:,} character safety limit.")
    return content.strip()


def validate_json_output(content: Any, required_keys: tuple[str, ...] = ()) -> dict[str, Any]:
    """Validate structured JSON model output against required top-level keys."""
    text = validate_output(content)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Output failed validation: expected valid JSON ({exc.msg}).") from exc
    if not isinstance(parsed, dict):
        raise ValueError("Output failed validation: expected a JSON object.")
    missing = [k for k in required_keys if k not in parsed]
    if missing:
        raise ValueError(f"Output failed validation: missing required key(s): {', '.join(missing)}.")
    return parsed


def transient_error(error: Exception) -> bool:
    if isinstance(error, (APITimeoutError, APIConnectionError, RateLimitError, InternalServerError)):
        return True
    if isinstance(error, APIStatusError):
        return error.status_code >= 500 or error.status_code == 429
    return False


def _client(timeout_seconds: float | None = None) -> OpenAI:
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("OPENAI_API_KEY is not configured. Add it to the backend environment to enable live calls.")
    timeout = timeout_seconds if timeout_seconds is not None else get_timeout_seconds()
    return OpenAI(api_key=key, timeout=timeout, max_retries=0)


@dataclass
class Completion:
    text: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    duration_ms: int
    retries: int
    call_id: str
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    is_mock: bool = False
    validation_status: str = "valid"
    prompt_chars: int | None = None


def record_policy_event(call_id: str, task: str, model: str, decision: str, *, mock: bool) -> None:
    emit_event("model_policy_selected", call_id=call_id, task=task, model=model, decision=decision, mock=mock)


def complete(
    messages: list[dict[str, str]],
    model: str,
    task: str,
    temperature: float = 0.4,
    top_p: float = 1.0,
    max_tokens: int = 500,
    call: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    db_path: Path | None = None,
    ledger_path: Path | None = None,
) -> Completion:
    if not messages or any(not isinstance(m.get("content"), str) for m in messages):
        raise ValueError("messages must contain text content")
    prompt = "\n".join(m["content"] for m in messages)
    call_id = str(uuid.uuid4())
    enforce_budget(
        prompt,
        temperature=temperature,
        top_p=top_p,
        max_tokens=max_tokens,
        task=task,
        model=model,
        call_id=call_id,
        record_rejection=True,
        db_path=db_path,
        ledger_path=ledger_path,
    )
    timeout_s = get_timeout_seconds()
    max_attempts = get_max_attempts()
    client_call = call
    started = time.monotonic()

    for attempt in range(max_attempts):
        try:
            if client_call is None:
                client_call = _client(timeout_s).chat.completions.create
            response = client_call(
                model=model,
                messages=messages,
                temperature=temperature,
                top_p=top_p,
                max_tokens=max_tokens,
                timeout=timeout_s,
            )
            choices = getattr(response, "choices", None)
            if not choices:
                duration_ms = int((time.monotonic() - started) * 1000)
                emit_event(
                    "output_quarantined",
                    level=logging.WARNING,
                    call_id=call_id,
                    task=task,
                    model=model,
                    attempt=attempt + 1,
                    reason="Output failed validation: provider returned no choices.",
                    raw_len=None,
                )
                save_failure(
                    call_id,
                    task,
                    model,
                    duration_ms,
                    attempt,
                    "ValidationError",
                    db_path=db_path,
                    ledger_path=ledger_path,
                    status="quarantined",
                    temperature=temperature,
                    top_p=top_p,
                    max_tokens=max_tokens,
                    validation_status="quarantined",
                    prompt_chars=len(prompt),
                )
                raise ValueError("Output failed validation: provider returned no choices.")
            choice = choices[0]
            message = getattr(choice, "message", None)
            content = getattr(message, "content", None)
            try:
                text = validate_output(content)
            except ValueError as val_exc:
                duration_ms = int((time.monotonic() - started) * 1000)
                emit_event(
                    "output_quarantined",
                    level=logging.WARNING,
                    call_id=call_id,
                    task=task,
                    model=model,
                    attempt=attempt + 1,
                    reason=str(val_exc),
                    raw_len=len(content) if isinstance(content, str) else None,
                )
                save_failure(
                    call_id,
                    task,
                    model,
                    duration_ms,
                    attempt,
                    "ValidationError",
                    db_path=db_path,
                    ledger_path=ledger_path,
                    status="quarantined",
                    temperature=temperature,
                    top_p=top_p,
                    max_tokens=max_tokens,
                    validation_status="quarantined",
                    prompt_chars=len(prompt),
                )
                raise

            usage = getattr(response, "usage", None)
            duration_ms = int((time.monotonic() - started) * 1000)
            emit_event(
                "model_call_succeeded",
                call_id=call_id,
                task=task,
                model=model,
                attempt=attempt + 1,
                timeout_s=timeout_s,
                duration_ms=duration_ms,
                retries=attempt,
                validation_status="valid",
            )
            return Completion(
                text=text,
                model=model,
                input_tokens=getattr(usage, "prompt_tokens", None),
                output_tokens=getattr(usage, "completion_tokens", None),
                duration_ms=duration_ms,
                retries=attempt,
                call_id=call_id,
                temperature=temperature,
                top_p=top_p,
                max_tokens=max_tokens,
                is_mock=False,
                validation_status="valid",
                prompt_chars=len(prompt),
            )
        except ValueError:
            raise
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            if isinstance(exc, APITimeoutError):
                emit_event(
                    "model_timeout",
                    level=logging.WARNING,
                    call_id=call_id,
                    task=task,
                    model=model,
                    attempt=attempt + 1,
                    timeout_s=timeout_s,
                )
            is_retryable = transient_error(exc)
            if attempt + 1 >= max_attempts or not is_retryable:
                if is_retryable and attempt + 1 >= max_attempts:
                    emit_event(
                        "model_hop_limit_reached",
                        level=logging.ERROR,
                        call_id=call_id,
                        task=task,
                        model=model,
                        limit=max_attempts,
                        error_category=type(exc).__name__,
                    )
                else:
                    emit_event(
                        "model_call_failed",
                        level=logging.ERROR,
                        call_id=call_id,
                        task=task,
                        model=model,
                        attempt=attempt + 1,
                        retryable=is_retryable,
                        error_category=type(exc).__name__,
                    )
                try:
                    save_failure(
                        call_id,
                        task,
                        model,
                        duration_ms,
                        attempt,
                        type(exc).__name__,
                        db_path=db_path,
                        ledger_path=ledger_path,
                        status="failed",
                        temperature=temperature,
                        top_p=top_p,
                        max_tokens=max_tokens,
                        prompt_chars=len(prompt),
                    )
                except Exception:
                    log.exception("failed_call_persistence_error call_id=%s", call_id)
                raise
            delay = min(0.8 * (2**attempt) + random.uniform(0, 0.15), 3.0)
            emit_event(
                "model_retry",
                level=logging.WARNING,
                call_id=call_id,
                task=task,
                model=model,
                attempt=attempt + 1,
                next_attempt=attempt + 2,
                delay_s=round(delay, 3),
                error_category=type(exc).__name__,
            )
            sleep(delay)
    raise RuntimeError("Hard API hop cap reached")


def mock_completion(
    messages: list[dict[str, str]],
    model: str,
    task: str,
    temperature: float = 0.4,
    top_p: float = 1.0,
    max_tokens: int = 500,
    **kw: Any,
) -> Completion:
    prompt = "\n".join(m["content"] for m in messages)
    enforce_budget(
        prompt,
        temperature=temperature,
        top_p=top_p,
        max_tokens=max_tokens,
        task=task,
        model=model,
    )
    user_text = messages[-1]["content"]
    raw_content = f"Mock mode response for {task}: {user_text[:180]}"
    # Respect very tight max_tokens budgets visibly in mock mode as well.
    max_mock_chars = max(12, max_tokens * 4)
    if len(raw_content) > max_mock_chars:
        raw_content = raw_content[:max_mock_chars]
    content = validate_output(raw_content)
    return Completion(
        text=content,
        model=model,
        input_tokens=token_estimate(prompt),
        output_tokens=min(token_estimate(content), max_tokens),
        duration_ms=8,
        retries=0,
        call_id=str(uuid.uuid4()),
        temperature=temperature,
        top_p=top_p,
        max_tokens=max_tokens,
        is_mock=True,
        validation_status="valid",
        prompt_chars=len(prompt),
    )


def save_completion(
    result: Completion,
    task: str,
    status: str = "completed",
    decision: str | None = None,
    error_category: str | None = None,
    db_path: Path | None = None,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    pricing = pricing_metadata()
    record = {
        "schema_version": SCHEMA_VERSION,
        "id": result.call_id,
        "created_at": now_iso(),
        "task": task,
        "model": result.model,
        "status": status,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "duration_ms": result.duration_ms,
        "estimated_cost": estimate_cost(result.model, result.input_tokens, result.output_tokens),
        "pricing_version": pricing["pricing_version"],
        "retries": result.retries,
        "decision": decision,
        "error_category": error_category,
        "result": redact_secrets(result.text),
        "temperature": result.temperature,
        "top_p": result.top_p,
        "max_tokens": result.max_tokens,
        "is_mock": result.is_mock,
        "validation_status": result.validation_status,
        "prompt_chars": result.prompt_chars,
    }
    record_call(record, db_path, ledger_path)
    return record


def save_failure(
    call_id: str,
    task: str,
    model: str,
    duration_ms: int,
    retries: int,
    category: str,
    db_path: Path | None = None,
    ledger_path: Path | None = None,
    status: str = "failed",
    temperature: float | None = None,
    top_p: float | None = None,
    max_tokens: int | None = None,
    is_mock: bool = False,
    validation_status: str | None = None,
    prompt_chars: int | None = None,
) -> dict[str, Any]:
    pricing = pricing_metadata()
    record = {
        "schema_version": SCHEMA_VERSION,
        "id": call_id,
        "created_at": now_iso(),
        "task": task,
        "model": model,
        "status": status,
        "input_tokens": None,
        "output_tokens": None,
        "duration_ms": duration_ms,
        "estimated_cost": None,
        "pricing_version": pricing["pricing_version"],
        "retries": retries,
        "decision": None,
        "error_category": category,
        "result": None,
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_tokens,
        "is_mock": is_mock,
        "validation_status": validation_status or status,
        "prompt_chars": prompt_chars,
    }
    record_call(record, db_path, ledger_path)
    return record


PROMPTS: list[tuple[str, str]] = [
    ("summarize", "Summarize the purpose of an API in one sentence."),
    ("rewrite", "Rewrite this sentence more clearly: The task was done by the team."),
    ("classify", "Classify the sentiment as positive, neutral, or negative: The delivery arrived on time."),
    ("extract", "Extract the city from this sentence: The conference is in Toronto."),
    ("explain", "Explain a Python dictionary in one short paragraph."),
    ("plan", "Give three steps for preparing a short team meeting."),
    ("compare", "Give one similarity and one difference between REST and GraphQL."),
    ("validate", "Return exactly the word valid."),
    ("creative", "Write a two-line original description of a rainy morning."),
    ("reason", "A box has 3 red and 2 blue pens. How many pens are there? Answer with the number and a brief explanation."),
]


def check_prompt_quality(prompt_id: str, text: str | None, *, is_mock: bool = False) -> dict[str, Any]:
    """Deterministic objective quality check per prompt ID (mock outputs are marked simulated)."""
    if not text or not text.strip():
        return {"passed": False, "rule": "non_empty", "simulated": is_mock}
    lower = text.strip().lower()
    if is_mock:
        return {"passed": True, "rule": "mock_non_empty", "simulated": True}
    checks: dict[str, tuple[bool, str]] = {
        "validate": (lower == "valid", "exact_match:valid"),
        "extract": ("toronto" in lower, "contains:toronto"),
        "classify": (any(w in lower for w in ("positive", "neutral", "negative")), "sentiment_label"),
        "reason": (bool(re.search(r"\b5\b|five", lower)), "contains:5"),
        "compare": ("rest" in lower and "graphql" in lower, "mentions:rest+graphql"),
        "plan": (len(text.strip()) >= 20, "min_len:20"),
    }
    if prompt_id in checks:
        passed, rule = checks[prompt_id]
        return {"passed": passed, "rule": rule, "simulated": False}
    return {"passed": len(text.strip()) >= 10, "rule": "min_len:10", "simulated": False}


def summarize_experiment(results: list[dict[str, Any]]) -> dict[str, Any]:
    completed = [r for r in results if r.get("status") == "completed"]
    failed = len(results) - len(completed)
    latencies = [int(r["duration_ms"]) for r in completed if r.get("duration_ms") is not None]
    out_chars = [len(r.get("text") or "") for r in completed]
    total_in = sum(r.get("input_tokens") or 0 for r in completed)
    total_out = sum(r.get("output_tokens") or 0 for r in completed)
    q_checked = [r for r in completed if isinstance(r.get("quality_check"), dict)]
    q_passed = sum(1 for r in q_checked if r["quality_check"].get("passed"))
    costs = [float(r["estimated_cost"]) for r in completed if r.get("estimated_cost") is not None]
    return {
        "total": len(results),
        "completed": len(completed),
        "failed": failed,
        "quality_passed": q_passed,
        "quality_pass_rate": round(q_passed / len(q_checked), 4) if q_checked else None,
        "latency_ms_min": min(latencies) if latencies else None,
        "latency_ms_avg": round(sum(latencies) / len(latencies), 2) if latencies else None,
        "latency_ms_max": max(latencies) if latencies else None,
        "avg_output_chars": round(sum(out_chars) / len(out_chars), 2) if out_chars else None,
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "known_cost_usd": round(sum(costs), 8) if costs else None,
        "unknown_cost_count": sum(1 for r in completed if r.get("estimated_cost") is None),
    }


def evaluate_model_policy(
    prompts: list[tuple[str, str]] | None = None,
    *,
    temperature: float = 0.2,
    top_p: float = 1.0,
    max_tokens: int = 300,
    mock: bool = True,
    runner: Callable[..., Completion] | None = None,
    db_path: Path | None = None,
    ledger_path: Path | None = None,
) -> dict[str, Any]:
    """Compare 'mini', 'frontier', and 'auto' routing on the prompt set with measured evidence."""
    items = prompts if prompts is not None else PROMPTS
    strategies = ("mini", "frontier", "auto")
    catalog = load_pricing_catalog()
    mini_id, frontier_id = model_config()
    strategy_summaries: list[dict[str, Any]] = []
    routing_decisions: list[dict[str, Any]] = []

    for strategy in strategies:
        rows: list[dict[str, Any]] = []
        mini_count = 0
        frontier_count = 0
        for prompt_id, prompt in items:
            model, decision = select_model(prompt, None if strategy == "auto" else strategy, task_type=prompt_id)
            if model == frontier_id:
                frontier_count += 1
            else:
                mini_count += 1
            if strategy == "auto":
                routing_decisions.append({"prompt_id": prompt_id, "selected_model": model, "decision": decision})
            try:
                if runner is not None:
                    res = runner(prompt, model, temperature, top_p, max_tokens)
                elif mock:
                    res = mock_completion(
                        [{"role": "user", "content": prompt}],
                        model,
                        f"policy:{strategy}",
                        temperature=temperature,
                        top_p=top_p,
                        max_tokens=max_tokens,
                    )
                else:
                    res = complete(
                        [{"role": "user", "content": prompt}],
                        model,
                        f"policy:{strategy}",
                        temperature=temperature,
                        top_p=top_p,
                        max_tokens=max_tokens,
                        db_path=db_path,
                        ledger_path=ledger_path,
                    )
                save_completion(res, f"policy:{strategy}", decision=decision, db_path=db_path, ledger_path=ledger_path)
                qc = check_prompt_quality(prompt_id, res.text, is_mock=res.is_mock)
                rows.append({
                    "prompt_id": prompt_id,
                    "model": model,
                    "text": res.text,
                    "input_tokens": res.input_tokens,
                    "output_tokens": res.output_tokens,
                    "duration_ms": res.duration_ms,
                    "estimated_cost": estimate_cost(model, res.input_tokens, res.output_tokens, catalog),
                    "quality_check": qc,
                    "status": "completed",
                })
            except Exception as exc:
                rows.append({"prompt_id": prompt_id, "model": model, "status": "failed", "error": type(exc).__name__})
        summary = summarize_experiment(rows)
        summary.update({
            "strategy": strategy,
            "mini_calls": mini_count,
            "frontier_calls": frontier_count,
            "mini_share": round(mini_count / len(items), 4) if items else 0.0,
        })
        strategy_summaries.append(summary)

    return {
        "mode": "mock" if mock and runner is None else "live",
        "mini_model": mini_id,
        "frontier_model": frontier_id,
        "prompts_evaluated": len(items),
        "strategies": strategy_summaries,
        "routing_decisions": routing_decisions,
        "note": (
            "Simulated mock measurements verify routing logic and accounting pipelines only; "
            "do not report mock outputs as live model quality or latency benchmarks."
            if mock and runner is None
            else "Live measurements captured with configured models; unknown prices remain null."
        ),
    }


class SlidingWindowRateLimiter:
    """Thread-safe in-memory sliding-window rate limiter."""

    def __init__(self, max_requests: int = 120, window_seconds: float = 60.0) -> None:
        self.max_requests = max_requests
        self.window_seconds = window_seconds
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, now: float | None = None) -> tuple[bool, int]:
        ts = now if now is not None else time.monotonic()
        cutoff = ts - self.window_seconds
        with self._lock:
            bucket = self._hits.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= self.max_requests:
                return False, 0
            bucket.append(ts)
            return True, self.max_requests - len(bucket)


def scan_for_secrets(paths: list[Path], ignore_names: set[str] | None = None) -> list[str]:
    """Scan text files for OpenAI key-like secrets. Returns list of 'path:line' findings."""
    findings: list[str] = []
    skip = ignore_names or set()
    for base in paths:
        if not base.exists():
            continue
        files = [base] if base.is_file() else [p for p in base.rglob("*") if p.is_file()]
        for file_path in files:
            if file_path.name in skip or any(part in {"node_modules", ".venv", "__pycache__", "dist", ".pytest_cache"} for part in file_path.parts):
                continue
            try:
                content = file_path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for idx, line in enumerate(content.splitlines(), start=1):
                if _SECRET_RE.search(line):
                    findings.append(f"{file_path}:{idx}")
    return findings


PROMPTS_DICT: dict[str, str] = dict(PROMPTS)
