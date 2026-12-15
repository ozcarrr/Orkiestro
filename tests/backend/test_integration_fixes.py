"""Tests for changes made during Phase 3 integration: resolver veto, look-alike sweep, discovery stop rule."""
from google.genai import types

from tests.backend.conftest import FakeLLM
from orkiestro import agents, db, worker
from orkiestro.llm import LLM


def q(sql, *args):
    with db.pool().connection() as c:
        return c.execute(sql, args).fetchall()


def test_lookalike_sweep_surfaces_same_name_customer(sandbox, make_run):
    _, run = make_run()
    llm = FakeLLM(run, discovery_calls=[])
    agents.discovery(run, llm, {"email": "jane.doe@example.com", "full_name": "Jane Doe"}, 1)
    paths = dict(q("select locator, path from orkiestro.hits where run_id=%s", run))
    assert paths["pg:sandbox.customers:2"].startswith("candidate:") or paths["pg:sandbox.customers:2"].startswith("direct")
    assert "pg:sandbox.customers:3" not in paths   # unrelated person is not a candidate


def test_resolver_vetoes_llm_match_on_other_customer(sandbox, make_run):
    _, run = make_run()
    llm = FakeLLM(run)
    llm.verdict_override = {"customers": "match"}   # the LLM wrongly claims the same-name decoy is the subject
    worker.drain(llm)
    v = dict(q("select locator, verdict from orkiestro.hits where run_id=%s", run))
    assert v["pg:sandbox.customers:2"] == "uncertain"
    assert q("select count(*) from orkiestro.trace_steps where run_id=%s and kind='guardrail' and summary like 'veto:%%'", run)[0][0] == 1
    planned = [r[0] for r in q("""select pi.locator from orkiestro.plan_items pi join orkiestro.plans p using (plan_id)
                                  where p.run_id=%s""", run)]
    assert "pg:sandbox.customers:2" not in planned


class _Resp:
    def __init__(self):
        fc = types.FunctionCall(name="list_tables", args={})
        self.function_calls = [fc]
        self.text = ""
        self.candidates = [types.Candidate(content=types.Content(role="model", parts=[types.Part(function_call=fc)]))]

        class U:
            prompt_token_count, candidates_token_count, thoughts_token_count = 10, 1, 0
        self.usage_metadata = U()


def test_tool_loop_stops_when_idle(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setattr(LLM, "_raw", lambda self, contents, cfg: _Resp())
    idle = {"n": 0}

    def execute(name, args):
        idle["n"] += 1
        return {"tables": []}
    used = LLM(run).tool_loop("discovery", "s", "g", [], execute, max_calls=25,
                              should_stop=lambda: "idle" if idle["n"] >= agents.IDLE_STOP else None)
    assert used == agents.IDLE_STOP
    assert q("select count(*) from orkiestro.trace_steps where run_id=%s and summary like 'discovery stopped:%%'", run)[0][0] == 1


def test_cost_uses_model_price_table(monkeypatch):
    import pytest
    from orkiestro.llm import cost_of
    assert cost_of(1_000_000, 0, "gemini-3.1-flash-lite") == pytest.approx(0.25)
    assert cost_of(0, 1_000_000, "gemini-3.5-flash-lite") == pytest.approx(2.50)
    monkeypatch.setenv("ORK_MODEL", "gemini-3.5-flash-lite")
    assert cost_of(1_000_000, 0) == pytest.approx(0.30)
    with pytest.raises(KeyError):
        cost_of(1, 1, "unknown-model")
