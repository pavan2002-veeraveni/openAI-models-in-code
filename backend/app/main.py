from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from openai import APITimeoutError, AsyncOpenAI
from pydantic import BaseModel, Field

from . import core

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("assessment.api")

app = FastAPI(title="OpenAI Models Assessment Console", version="1.1.0")
_cors_origins = [
    origin.strip()
    for origin in os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173").split(",")
    if origin.strip()
]
app.add_middleware(CORSMiddleware, allow_origins=_cors_origins, allow_methods=["GET", "POST"], allow_headers=["*"])

_rate_limit_per_min = max(10, int(os.getenv("RATE_LIMIT_PER_MIN", "120")))
_rate_limiter = core.SlidingWindowRateLimiter(max_requests=_rate_limit_per_min, window_seconds=60.0)


@app.middleware("http")
async def rate_limit_middleware(request: Request, call_next):
    path = request.url.path
    if path.startswith("/api/") and path != "/api/health":
        client_host = request.client.host if request.client else "unknown"
        allowed, remaining = _rate_limiter.allow(client_host)
        if not allowed:
            core.emit_event("rate_limited", level=logging.WARNING, client=client_host, path=path)
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded. Wait briefly before retrying."},
                headers={"X-RateLimit-Remaining": "0"},
            )
        response = await call_next(request)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        return response
    return await call_next(request)


core.init_db()


class RunRequest(BaseModel):
    prompt: str = Field(min_length=1, max_length=core.MAX_INPUT_CHARS)
    model: Literal["auto", "mini", "frontier"] = "auto"
    temperature: float = Field(default=0.4, ge=0, le=2)
    top_p: float = Field(default=1.0, gt=0, le=1)
    max_tokens: int = Field(default=500, ge=1, le=core.MAX_OUTPUT_TOKENS)
    mock: bool = False


class ExperimentRequest(BaseModel):
    prompt: str | None = Field(default=None, max_length=core.MAX_INPUT_CHARS)
    model: Literal["auto", "mini", "frontier"] = "auto"
    temperature: float = Field(default=0.4, ge=0, le=2)
    top_p: float = Field(default=1.0, gt=0, le=1)
    max_tokens: int = Field(default=500, ge=1, le=core.MAX_OUTPUT_TOKENS)
    mock: bool = False


class PolicyEvalRequest(BaseModel):
    temperature: float = Field(default=0.2, ge=0, le=2)
    top_p: float = Field(default=1.0, gt=0, le=1)
    max_tokens: int = Field(default=300, ge=1, le=core.MAX_OUTPUT_TOKENS)
    mock: bool = True


DEFAULT_PARAMETER_SWEEP: tuple[tuple[str, float, float, int], ...] = (
    ("baseline", 0.4, 1.0, 300),
    ("low-temp", 0.0, 1.0, 300),
    ("high-temp", 1.2, 0.9, 300),
    ("tight-max-tokens", 0.4, 1.0, 12),
)


def execute(req: RunRequest, task: str) -> tuple[core.Completion, str]:
    model, decision = core.select_model(req.prompt, None if req.model == "auto" else req.model)
    core.emit_event("model_policy_selected", task=task, model=model, decision=decision, mock=req.mock)
    if req.mock:
        result = core.mock_completion(
            [{"role": "user", "content": req.prompt}],
            model,
            task,
            temperature=req.temperature,
            top_p=req.top_p,
            max_tokens=req.max_tokens,
        )
    else:
        result = core.complete(
            [{"role": "user", "content": req.prompt}],
            model,
            task,
            req.temperature,
            req.top_p,
            req.max_tokens,
        )
    core.save_completion(result, task, decision=decision)
    return result, decision


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "api_key_configured": bool(os.getenv("OPENAI_API_KEY")),
        "mock_mode_available": True,
        "schema_version": core.SCHEMA_VERSION,
    }


@app.get("/api/calls")
def calls(limit: int = Query(default=100, ge=1, le=500)):
    return {"calls": core.list_calls(limit)}


@app.get("/api/ledger/summary")
def get_ledger_summary():
    return core.ledger_summary()


@app.get("/api/ledger/export")
def export_ledger(limit: int = Query(default=500, ge=1, le=2000)):
    content = core.export_ledger_jsonl(limit=limit)
    return PlainTextResponse(
        content=content,
        media_type="application/x-ndjson",
        headers={"Content-Disposition": 'attachment; filename="usage.jsonl"'},
    )


@app.get("/api/status/evidence")
def status_evidence():
    mini, frontier = core.model_config()
    return {
        "api_key_configured": bool(os.getenv("OPENAI_API_KEY")),
        "models": {"mini": mini, "frontier": frontier},
        "guardrails": {
            "max_attempts": core.get_max_attempts(),
            "max_hops": core.MAX_HOPS,
            "timeout_seconds": core.get_timeout_seconds(),
            "max_input_chars": core.MAX_INPUT_CHARS,
            "max_output_tokens": core.MAX_OUTPUT_TOKENS,
            "max_total_estimated_tokens": core.MAX_TOTAL_ESTIMATED_TOKENS,
            "max_output_chars": core.MAX_OUTPUT_CHARS,
            "max_stream_chunks": core.MAX_STREAM_CHUNKS,
            "rate_limit_per_min": _rate_limit_per_min,
            "secret_hygiene": "env-only OPENAI_API_KEY + redaction",
        },
        "pricing": core.pricing_metadata(),
        "prompts_defined": len(core.PROMPTS),
        "ledger": core.ledger_summary(),
    }


@app.post("/api/complete")
def complete(req: RunRequest):
    try:
        result, decision = execute(req, "playground")
        return {
            "id": result.call_id,
            "text": result.text,
            "model": result.model,
            "decision": decision,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "duration_ms": result.duration_ms,
            "retries": result.retries,
            "is_mock": result.is_mock,
            "validation_status": result.validation_status,
            "estimated_cost": core.estimate_cost(result.model, result.input_tokens, result.output_tokens),
        }
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        log.exception("model_call_failed")
        raise HTTPException(502, f"Model call failed ({type(exc).__name__}). Check backend logs for the request trace.") from exc


@app.post("/api/experiment")
def experiment(req: ExperimentRequest):
    rows: list[dict] = []
    catalog = core.load_pricing_catalog()
    for prompt_id, prompt in core.PROMPTS:
        model = "unknown"
        decision = None
        try:
            model, decision = core.select_model(prompt, None if req.model == "auto" else req.model, task_type=prompt_id)
            core.enforce_budget(
                prompt,
                temperature=req.temperature,
                top_p=req.top_p,
                max_tokens=req.max_tokens,
                task="experiment",
                model=model,
                record_rejection=True,
            )
            started = time.monotonic()
            if req.mock:
                result = core.mock_completion(
                    [{"role": "user", "content": prompt}],
                    model,
                    "experiment",
                    temperature=req.temperature,
                    top_p=req.top_p,
                    max_tokens=req.max_tokens,
                )
            else:
                result = core.complete(
                    [{"role": "user", "content": prompt}],
                    model,
                    "experiment",
                    req.temperature,
                    req.top_p,
                    req.max_tokens,
                )
            result.duration_ms = int((time.monotonic() - started) * 1000)
            core.save_completion(result, "experiment", decision=decision)
            qc = core.check_prompt_quality(prompt_id, result.text, is_mock=result.is_mock)
            rows.append({
                "prompt_id": prompt_id,
                "prompt": prompt,
                "text": result.text,
                "model": model,
                "decision": decision,
                "temperature": req.temperature,
                "top_p": req.top_p,
                "max_tokens": req.max_tokens,
                "input_tokens": result.input_tokens,
                "output_tokens": result.output_tokens,
                "output_chars": len(result.text),
                "duration_ms": result.duration_ms,
                "is_mock": result.is_mock,
                "validation_status": result.validation_status,
                "quality_check": qc,
                "estimated_cost": core.estimate_cost(model, result.input_tokens, result.output_tokens, catalog),
                "status": "completed",
            })
        except Exception as exc:
            rows.append({
                "prompt_id": prompt_id,
                "prompt": prompt,
                "model": model,
                "temperature": req.temperature,
                "top_p": req.top_p,
                "max_tokens": req.max_tokens,
                "status": "failed",
                "error": type(exc).__name__,
                "detail": core.redact_secrets(str(exc)),
            })
            if not req.mock:
                break
    return {
        "mode": "mock" if req.mock else "live",
        "settings": {
            "model": req.model,
            "temperature": req.temperature,
            "top_p": req.top_p,
            "max_tokens": req.max_tokens,
        },
        "prompts_defined": len(core.PROMPTS),
        "summary": core.summarize_experiment(rows),
        "results": rows,
        "note": "Sampling is non-deterministic. Costs are unknown until verified model prices are configured.",
    }


@app.post("/api/experiment/sweep")
def experiment_sweep(req: PolicyEvalRequest):
    """Run four controlled parameter presets across the 10-prompt suite for side-by-side comparison."""
    configs: list[dict] = []
    for label, temp, top_p, max_tok in DEFAULT_PARAMETER_SWEEP:
        res = experiment(
            ExperimentRequest(model="auto", temperature=temp, top_p=top_p, max_tokens=max_tok, mock=req.mock)
        )
        configs.append({
            "label": label,
            "temperature": temp,
            "top_p": top_p,
            "max_tokens": max_tok,
            "summary": res["summary"],
        })
    return {
        "mode": "mock" if req.mock else "live",
        "prompts_defined": len(core.PROMPTS),
        "configs": configs,
        "note": (
            "Simulated mock sweep confirms measurement pipeline and max_tokens truncation. "
            "Run in live mode with OPENAI_API_KEY for real sampling variation."
            if req.mock
            else "Live parameter sweep captured across the 10 fixed prompts. Sampling is non-deterministic."
        ),
    }


@app.post("/api/policy/evaluate")
def policy_evaluate(req: PolicyEvalRequest):
    return core.evaluate_model_policy(
        temperature=req.temperature,
        top_p=req.top_p,
        max_tokens=req.max_tokens,
        mock=req.mock,
    )


@app.post("/api/stream")
async def stream(req: RunRequest):
    call_id = uuid.uuid4().hex
    model, decision = core.select_model(req.prompt, None if req.model == "auto" else req.model)
    try:
        core.enforce_budget(
            req.prompt,
            temperature=req.temperature,
            top_p=req.top_p,
            max_tokens=req.max_tokens,
            task="stream",
            model=model,
            call_id=call_id,
            record_rejection=True,
        )
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc

    core.emit_event("model_policy_selected", call_id=call_id, task="stream", model=model, decision=decision, mock=req.mock)

    async def events():
        started = time.monotonic()
        chunk_count = 0
        text = ""
        input_tokens: int | None = None
        output_tokens: int | None = None
        client: AsyncOpenAI | None = None
        try:
            if req.mock:
                result = core.mock_completion(
                    [{"role": "user", "content": req.prompt}],
                    model,
                    "stream",
                    temperature=req.temperature,
                    top_p=req.top_p,
                    max_tokens=req.max_tokens,
                )
                result.call_id = call_id
                for part in result.text.split(" "):
                    chunk_count += 1
                    if chunk_count > core.MAX_STREAM_CHUNKS:
                        core.emit_event("stream_chunk_limit_reached", level=logging.ERROR, call_id=call_id, limit=core.MAX_STREAM_CHUNKS)
                        raise RuntimeError("Hard stream chunk cap reached.")
                    piece = part + " "
                    text += piece
                    yield f"data: {json.dumps({'type': 'chunk', 'text': piece, 'index': chunk_count})}\n\n"
                    await asyncio.sleep(0.02)
                result.duration_ms = int((time.monotonic() - started) * 1000)
                input_tokens, output_tokens = result.input_tokens, result.output_tokens
            else:
                key = os.getenv("OPENAI_API_KEY")
                if not key:
                    raise RuntimeError("OPENAI_API_KEY is not configured. Add it to the backend environment to enable live calls.")
                timeout_s = core.get_timeout_seconds()
                client = AsyncOpenAI(api_key=key, timeout=timeout_s, max_retries=0)
                response = await client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": req.prompt}],
                    temperature=req.temperature,
                    top_p=req.top_p,
                    max_tokens=req.max_tokens,
                    stream=True,
                    stream_options={"include_usage": True},
                    timeout=timeout_s,
                )
                try:
                    async for chunk in response:
                        usage = getattr(chunk, "usage", None)
                        if usage is not None:
                            input_tokens = getattr(usage, "prompt_tokens", input_tokens)
                            output_tokens = getattr(usage, "completion_tokens", output_tokens)
                        if not chunk.choices:
                            continue
                        delta = chunk.choices[0].delta.content
                        if delta:
                            chunk_count += 1
                            if chunk_count > core.MAX_STREAM_CHUNKS:
                                core.emit_event("stream_chunk_limit_reached", level=logging.ERROR, call_id=call_id, limit=core.MAX_STREAM_CHUNKS)
                                raise RuntimeError("Hard stream chunk cap reached.")
                            text += delta
                            yield f"data: {json.dumps({'type': 'chunk', 'text': delta, 'index': chunk_count})}\n\n"
                finally:
                    await response.close()
                validated = core.validate_output(text)
                result = core.Completion(
                    text=validated,
                    model=model,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    duration_ms=int((time.monotonic() - started) * 1000),
                    retries=0,
                    call_id=call_id,
                    temperature=req.temperature,
                    top_p=req.top_p,
                    max_tokens=req.max_tokens,
                    is_mock=False,
                    validation_status="valid",
                    prompt_chars=len(req.prompt),
                )
            core.save_completion(result, "stream", decision=decision)
            core.emit_event("stream_completed", call_id=call_id, model=model, chunks=chunk_count, duration_ms=result.duration_ms)
            yield f"data: {json.dumps({'type': 'done', 'id': result.call_id, 'model': model, 'chunks': chunk_count, 'input_tokens': input_tokens, 'output_tokens': output_tokens})}\n\n"
        except asyncio.CancelledError:
            duration_ms = int((time.monotonic() - started) * 1000)
            core.emit_event("stream_cancelled", call_id=call_id, model=model, chunks=chunk_count, duration_ms=duration_ms)
            try:
                core.save_failure(
                    call_id,
                    "stream",
                    model,
                    duration_ms,
                    0,
                    "CancelledError",
                    status="cancelled",
                    temperature=req.temperature,
                    top_p=req.top_p,
                    max_tokens=req.max_tokens,
                    is_mock=req.mock,
                    validation_status="cancelled",
                    prompt_chars=len(req.prompt),
                )
            except Exception:
                log.exception("cancelled_stream_persistence_error id=%s", call_id)
            raise
        except ValueError as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            core.emit_event("output_quarantined", level=logging.WARNING, call_id=call_id, task="stream", model=model, reason=str(exc))
            try:
                core.save_failure(
                    call_id,
                    "stream",
                    model,
                    duration_ms,
                    0,
                    "ValidationError",
                    status="quarantined",
                    temperature=req.temperature,
                    top_p=req.top_p,
                    max_tokens=req.max_tokens,
                    is_mock=req.mock,
                    validation_status="quarantined",
                    prompt_chars=len(req.prompt),
                )
            except Exception:
                log.exception("quarantined_stream_persistence_error id=%s", call_id)
            yield f"data: {json.dumps({'type': 'error', 'id': call_id, 'category': 'ValidationError', 'message': str(exc)})}\n\n"
        except Exception as exc:
            duration_ms = int((time.monotonic() - started) * 1000)
            if isinstance(exc, APITimeoutError):
                core.emit_event(
                    "model_timeout",
                    level=logging.WARNING,
                    call_id=call_id,
                    task="stream",
                    model=model,
                    timeout_s=core.get_timeout_seconds(),
                )
            category = "ConfigurationError" if isinstance(exc, RuntimeError) and "OPENAI_API_KEY" in str(exc) else type(exc).__name__
            core.emit_event("stream_failed", level=logging.ERROR, call_id=call_id, model=model, category=category, chunks=chunk_count)
            try:
                core.save_failure(
                    call_id,
                    "stream",
                    model,
                    duration_ms,
                    0,
                    category,
                    temperature=req.temperature,
                    top_p=req.top_p,
                    max_tokens=req.max_tokens,
                    is_mock=req.mock,
                    prompt_chars=len(req.prompt),
                )
            except Exception:
                log.exception("failed_stream_persistence_error id=%s", call_id)
            safe_msg = str(exc) if category == "ConfigurationError" else f"Stream failed ({category})."
            yield f"data: {json.dumps({'type': 'error', 'id': call_id, 'category': category, 'message': safe_msg})}\n\n"
        finally:
            if client is not None:
                await client.close()

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


_static_dir_env = os.getenv("FRONTEND_DIST")
_static_dir = Path(_static_dir_env).resolve() if _static_dir_env else (Path(__file__).resolve().parents[2] / "frontend" / "dist").resolve()

if _static_dir.is_dir() and (_static_dir / "index.html").is_file():
    _assets_dir = _static_dir / "assets"
    if _assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(_assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(404, "Not found")
        if full_path:
            candidate = (_static_dir / full_path).resolve()
            if candidate.is_relative_to(_static_dir) and candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(_static_dir / "index.html")
