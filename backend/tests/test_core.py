import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import core


def response(text="hello", in_tokens=4, out_tokens=2):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
                           usage=SimpleNamespace(prompt_tokens=in_tokens, completion_tokens=out_tokens))


def test_complete_success_and_retry():
    attempts=[]
    class Transient(Exception): pass
    # Use a known SDK transient subtype without constructing its complex response fields.
    from openai import APITimeoutError
    def call(**kwargs):
        attempts.append(kwargs)
        if len(attempts)==1: raise APITimeoutError(request=None)
        return response()
    sleeps=[]
    result=core.complete([{"role":"user","content":"test"}],"model","test",call=call,sleep=sleeps.append)
    assert result.text=="hello" and result.retries==1 and len(attempts)==2
    assert sleeps and sleeps[0] <= 1.0


def test_complete_failure_and_validation():
    def fail(**kwargs): raise ValueError("bad request")
    with pytest.raises(ValueError,match="bad request"):
        core.complete([{"role":"user","content":"test"}],"model","test",call=fail,sleep=lambda _:None)
    with pytest.raises(ValueError,match="validation"):
        core.validate_output("   ")


def test_budget_rejection():
    with pytest.raises(ValueError,match="Budget rejection"):
        core.complete([{"role":"user","content":"x"*core.MAX_INPUT_CHARS}],"model","test",max_tokens=1200,call=lambda **k:response())


def test_model_policy():
    assert core.select_model("Hi")[0]=="gpt-4o-mini"
    assert core.select_model("Please analyze this architecture")[0]=="gpt-4o"
    assert core.select_model("Hi","frontier")[0]=="gpt-4o"


def test_db_and_jsonl_ledger(tmp_path: Path):
    db=tmp_path/"calls.db"; ledger=tmp_path/"usage.jsonl"
    record={"schema_version":1,"id":"call-1","created_at":"2026-01-01T00:00:00Z","task":"test","model":"unknown",
            "status":"completed","input_tokens":4,"output_tokens":2,"duration_ms":12,"estimated_cost":None,
            "pricing_version":"unconfigured","retries":0,"decision":"mini","error_category":None,"result":"ok"}
    core.record_call(record,db,ledger)
    assert core.list_calls(db_path=db)[0]["id"]=="call-1"
    saved=json.loads(ledger.read_text(encoding="utf-8"))
    assert saved["estimated_cost"] is None and saved["input_tokens"]==4


def test_parameter_prompt_set_has_ten():
    assert len(core.PROMPTS)==10 and len({p[0] for p in core.PROMPTS})==10
