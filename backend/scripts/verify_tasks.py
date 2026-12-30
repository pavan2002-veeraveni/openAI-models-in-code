"""Single-command verification harness for Topic 13 Tasks 1-5 and all 6 guardrails.

Run from backend/:
    python -m scripts.verify_tasks              # all tasks (mock/offline mode)
    python -m scripts.verify_tasks --task 1     # single task (1, 2, 3, 4, 5, or guardrails)
    python -m scripts.verify_tasks --mode live  # requires OPENAI_API_KEY in env
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace

from app import core
from app import main as app_main
from openai import APITimeoutError


def _capture_guardrail_logs(tmp: Path) -> list[dict]:
    records: list[dict] = []

    class ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            try:
                records.append(json.loads(record.getMessage()))
            except json.JSONDecodeError:
                records.append({"event": "raw", "message": record.getMessage()})

    handler = ListHandler()
    logger = logging.getLogger("assessment")
    prev_level = logger.level
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)

    db = tmp / "guardrails.sqlite3"
    ledger = tmp / "guardrails.jsonl"
    try:
        # 1. Retry + recovery
        attempts = 0

        def flaky(**kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise APITimeoutError(request=None)
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="Recovered after retry"))],
                usage=SimpleNamespace(prompt_tokens=8, completion_tokens=4),
            )

        core.complete(
            [{"role": "user", "content": "retry demo"}],
            "gpt-4o-mini",
            "guardrail:retry",
            call=flaky,
            sleep=lambda _: None,
            db_path=db,
            ledger_path=ledger,
        )

        # 2. Timeout + Hop limit reached
        try:
            core.complete(
                [{"role": "user", "content": "always timeout demo"}],
                "gpt-4o-mini",
                "guardrail:hop-limit",
                call=lambda **kw: (_ for _ in ()).throw(APITimeoutError(request=None)),
                sleep=lambda _: None,
                db_path=db,
                ledger_path=ledger,
            )
        except APITimeoutError:
            pass

        # 3. Budget rejection
        try:
            core.complete(
                [{"role": "user", "content": "x" * core.MAX_INPUT_CHARS}],
                "gpt-4o-mini",
                "guardrail:budget",
                max_tokens=1200,
                call=lambda **kw: None,
                db_path=db,
                ledger_path=ledger,
            )
        except ValueError:
            pass

        # 4. Output validation quarantine (empty + no choices)
        try:
            core.complete(
                [{"role": "user", "content": "empty response demo"}],
                "gpt-4o-mini",
                "guardrail:quarantine",
                call=lambda **kw: SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="   "))],
                    usage=None,
                ),
                db_path=db,
                ledger_path=ledger,
            )
        except ValueError:
            pass
    finally:
        logger.removeHandler(handler)
        logger.setLevel(prev_level)
    return records


def _exercise_real_sse_stream(db: Path, ledger: Path) -> tuple[int, bool]:
    """Drive the real FastAPI /api/stream generator for completion and cancellation."""
    prev_db = os.environ.get("ASSESSMENT_DB")
    prev_ledger = os.environ.get("ASSESSMENT_LEDGER")
    os.environ["ASSESSMENT_DB"] = str(db)
    os.environ["ASSESSMENT_LEDGER"] = str(ledger)

    async def _run() -> tuple[int, bool]:
        chunks = 0
        req_ok = app_main.RunRequest(prompt="Verify real SSE streaming output", mock=True)
        resp_ok = await app_main.stream(req_ok)
        async for raw in resp_ok.body_iterator:
            if '"type": "chunk"' in raw:
                chunks += 1

        cancelled_recorded = False
        req_cancel = app_main.RunRequest(prompt="one two three four five six seven", mock=True)
        resp_cancel = await app_main.stream(req_cancel)
        gen = resp_cancel.body_iterator
        _ = await anext(gen)
        try:
            await gen.athrow(asyncio.CancelledError())
        except asyncio.CancelledError:
            cancelled_recorded = any(r["status"] == "cancelled" for r in core.list_calls(limit=5, db_path=db))
        return chunks, cancelled_recorded

    try:
        return asyncio.run(_run())
    finally:
        if prev_db is None:
            os.environ.pop("ASSESSMENT_DB", None)
        else:
            os.environ["ASSESSMENT_DB"] = prev_db
        if prev_ledger is None:
            os.environ.pop("ASSESSMENT_LEDGER", None)
        else:
            os.environ["ASSESSMENT_LEDGER"] = prev_ledger


def _format_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "| " + " | ".join("---" for _ in headers) + " |"]
    for row in rows:
        out.append("| " + " | ".join(row) + " |")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify Topic 13 tasks and generate evidence artifacts.")
    parser.add_argument("--mode", choices=("mock", "live"), default="mock")
    parser.add_argument("--task", choices=("all", "1", "2", "3", "4", "5", "guardrails"), default="all")
    parser.add_argument("--output-dir", default="../docs/evidence")
    args = parser.parse_args()

    is_mock = args.mode == "mock"
    if not is_mock and not os.getenv("OPENAI_API_KEY"):
        raise SystemExit("OPENAI_API_KEY must be set in environment for --mode live.")

    app_root = Path(__file__).resolve().parents[2]
    out_dir = Path(args.output_dir)
    if not out_dir.is_absolute():
        out_dir = (Path(__file__).resolve().parents[1] / out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    run_all = args.task == "all"
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        db = tmp / "verify.sqlite3"
        ledger = tmp / "usage.jsonl"

        g_logs: list[dict] = []
        if run_all or args.task in {"1", "guardrails"}:
            g_logs = _capture_guardrail_logs(tmp)
            if run_all:
                (out_dir / "guardrail-logs.jsonl").write_text(
                    "\n".join(json.dumps(r) for r in g_logs) + "\n", encoding="utf-8"
                )
            if args.task == "1":
                print(json.dumps({"task": 1, "events": g_logs}, indent=2))
                return 0

        param_rows: list[list[str]] = []
        if run_all or args.task in {"2", "4"}:
            for label, temp, top_p, max_tok in app_main.DEFAULT_PARAMETER_SWEEP:
                exp_rows = []
                for pid, prompt in core.PROMPTS:
                    model, decision = core.select_model(prompt, task_type=pid)
                    res = (
                        core.mock_completion([{"role": "user", "content": prompt}], model, f"param:{label}", temp, top_p, max_tok)
                        if is_mock
                        else core.complete([{"role": "user", "content": prompt}], model, f"param:{label}", temp, top_p, max_tok, db_path=db, ledger_path=ledger)
                    )
                    core.save_completion(res, f"param:{label}", decision=decision, db_path=db, ledger_path=ledger)
                    exp_rows.append({
                        "prompt_id": pid,
                        "text": res.text,
                        "input_tokens": res.input_tokens,
                        "output_tokens": res.output_tokens,
                        "duration_ms": res.duration_ms,
                        "estimated_cost": core.estimate_cost(model, res.input_tokens, res.output_tokens),
                        "quality_check": core.check_prompt_quality(pid, res.text, is_mock=res.is_mock),
                        "status": "completed",
                    })
                s = core.summarize_experiment(exp_rows)
                param_rows.append([
                    label, f"{temp}", f"{top_p}", f"{max_tok}",
                    f"{s['completed']}/{s['total']}", f"{s['avg_output_chars']}",
                    f"{s['total_input_tokens']}/{s['total_output_tokens']}", f"{s['latency_ms_avg']} ms",
                ])
            if args.task == "2":
                print(_format_table(["Config", "temp", "top_p", "max_tokens", "Completed", "Avg Chars", "In/Out Tokens", "Avg Latency"], param_rows))
                return 0

        stream_chunks = 0
        cancel_ok = False
        if run_all or args.task == "3":
            stream_chunks, cancel_ok = _exercise_real_sse_stream(db, ledger)
            if args.task == "3":
                print(json.dumps({"task": 3, "sse_chunks": stream_chunks, "cancel_persisted": cancel_ok}, indent=2))
                return 0 if cancel_ok else 1

        policy_rows: list[list[str]] = []
        if run_all or args.task == "5":
            policy = core.evaluate_model_policy(mock=is_mock, db_path=db, ledger_path=ledger)
            policy_rows = [
                [
                    s["strategy"],
                    f"{s['mini_calls']}/{s['frontier_calls']} ({int(s['mini_share'] * 100)}% mini)",
                    f"{s['total_input_tokens']}/{s['total_output_tokens']}",
                    f"{s['latency_ms_avg']} ms",
                    f"{int((s['quality_pass_rate'] or 0) * 100)}%",
                ]
                for s in policy["strategies"]
            ]
            if args.task == "5":
                print(_format_table(["Strategy", "Mini/Frontier", "In/Out Tokens", "Avg Latency", "Check Pass Rate"], policy_rows))
                return 0

        summary = core.ledger_summary(db_path=db)
        if args.task == "4":
            print(json.dumps({"task": 4, "ledger_summary": summary}, indent=2))
            return 0

        findings = core.scan_for_secrets(
            [app_root / "backend" / "app", app_root / "backend" / "tests", app_root / "frontend" / "src"]
        )
        if args.task == "guardrails":
            print(json.dumps({"guardrail_events": sorted({r.get("event") for r in g_logs}), "secret_findings": findings}, indent=2))
            return 0 if not findings else 1

    mode_banner = "SIMULATED / MOCK MODE (no live OpenAI API calls)" if is_mock else "LIVE OPENAI API MODE"
    report = f"""# Topic 13 — Automated Task & Guardrail Verification Report

> **Run Mode:** {mode_banner}
> **Pricing Catalog:** `{summary['pricing']['pricing_version']}` (`{summary['pricing']['currency']}`, `{summary['pricing']['unit']}`, configured models: {summary['pricing']['configured_models'] or 'none — unknown prices reported as null'})

## Task 2 — 10-Prompt Parameter Measurements

{_format_table(["Config", "temp", "top_p", "max_tokens", "Completed", "Avg Chars", "In/Out Tokens", "Avg Latency"], param_rows)}

## Task 3 — Streaming Check (Real FastAPI SSE Generator)

- Real SSE `chunk` events emitted: `{stream_chunks}`
- Mid-stream `asyncio.CancelledError` persisted as `status="cancelled"`: `{cancel_ok}`

## Task 4 — Usage Ledger Summary

- Total records persisted to SQLite & JSONL: `{summary['total_calls']}`
- Mock calls: `{summary['mock_calls']}` | Live calls: `{summary['live_calls']}`
- Total tokens (in / out): `{summary['total_input_tokens']} / {summary['total_output_tokens']}`
- Known cost USD: `{summary['known_cost_usd']}` | Unknown-cost calls: `{summary['unknown_cost_calls']}`

## Task 5 — Model Policy Comparison (`mini` vs `frontier` vs `auto`)

{_format_table(["Strategy", "Mini/Frontier", "In/Out Tokens", "Avg Latency", "Check Pass Rate"], policy_rows)}

## Guardrail Evidence (`docs/evidence/guardrail-logs.jsonl`)

- Structured events captured: `{len(g_logs)}`
- Events observed: `{sorted({r.get('event') for r in g_logs})}`
- Secret hygiene findings across `backend/app`, `backend/tests`, `frontend/src`: `{len(findings)}` findings (`{findings}`)

*Generated by `python -m scripts.verify_tasks --mode {args.mode}`. Do not present mock measurements as live OpenAI model benchmarks.*
"""
    report_path = out_dir / "task-verification-report.md"
    report_path.write_text(report, encoding="utf-8")
    print(report)
    print(f"Saved evidence to: {report_path} and {out_dir / 'guardrail-logs.jsonl'}")
    return 0 if (not findings and cancel_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
