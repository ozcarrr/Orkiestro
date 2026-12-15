import pytest
from pydantic import BaseModel

from orkiestro import llm as llmmod, openrouter, trace
from orkiestro.llm import BudgetExceeded, LLM, StepError


def Resp(text="", cost=None):
    """An OpenRouter chat completion response."""
    usage = {"prompt_tokens": 1000, "completion_tokens": 200}
    if cost is not None:
        usage["cost"] = cost
    return {"model": "google/gemini-3.1-flash-lite", "usage": usage,
            "choices": [{"message": {"role": "assistant", "content": text}}]}


class Out(BaseModel):
    n: int


def steps(run, kind):
    from orkiestro import db
    with db.pool().connection() as c:
        return c.execute("select summary from orkiestro.trace_steps where run_id=%s and kind=%s order by seq", (run, kind)).fetchall()


def test_retry_then_success_and_cost(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setattr(llmmod, "_sleep", lambda s: None)
    seq = iter([openrouter.APIError(429, "slow down"), openrouter.APIError(503, "x"), Resp('{"n": 3}')])

    def raw(self, req):
        r = next(seq)
        if isinstance(r, Exception):
            raise r
        return r
    monkeypatch.setattr(LLM, "_raw", raw)
    assert LLM(run).structured("planner", "t", "p", Out).n == 3
    assert len(steps(run, "retry")) == 2
    assert trace.run_cost(run) == pytest.approx((1000 * 0.25 + 200 * 1.5) / 1e6)


def test_retries_are_bounded(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setattr(llmmod, "_sleep", lambda s: None)
    calls = []

    def raw(self, req):
        calls.append(1)
        raise openrouter.APIError(500, "down")
    monkeypatch.setattr(LLM, "_raw", raw)
    with pytest.raises(openrouter.APIError):
        LLM(run).structured("planner", "t", "p", Out)
    assert len(calls) == 5 and len(steps(run, "retry")) == 4 and len(steps(run, "error")) == 1


def test_non_retryable_not_retried(sandbox, make_run, monkeypatch):
    _, run = make_run()
    calls = []

    def raw(self, req):
        calls.append(1)
        raise openrouter.APIError(400, "bad")
    monkeypatch.setattr(LLM, "_raw", raw)
    with pytest.raises(openrouter.APIError):
        LLM(run).structured("planner", "t", "p", Out)
    assert len(calls) == 1


def test_repair_call(sandbox, make_run, monkeypatch):
    _, run = make_run()
    seq = iter([Resp('{"n": "abc"}'), Resp('{"n": 7}')])
    prompts = []

    def raw(self, req):
        prompts.append(req["messages"][-1]["content"])
        return next(seq)
    monkeypatch.setattr(LLM, "_raw", raw)
    assert LLM(run).structured("planner", "t", "p", Out).n == 7
    assert "failed validation" in prompts[1]


def test_repair_fails_once(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setattr(LLM, "_raw", lambda self, req: Resp("nope"))
    with pytest.raises(StepError):
        LLM(run).structured("planner", "t", "p", Out)


def test_budget_exceeded(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setenv("ORK_RUN_BUDGET_USD", "0.0001")
    monkeypatch.setattr(LLM, "_raw", lambda self, req: Resp('{"n": 1}'))
    with pytest.raises(BudgetExceeded):
        LLM(run).structured("planner", "t", "p", Out)   # the first call alone costs more than the cap
    with pytest.raises(BudgetExceeded):
        LLM(run).structured("planner", "t", "p", Out)   # and the next call is refused up front


def test_summary_capped_at_160(sandbox, make_run):
    _, run = make_run()
    trace.step(run, "system", "decision", "x" * 500)
    from orkiestro import db
    with db.pool().connection() as c:
        assert c.execute("select max(char_length(summary)) from orkiestro.trace_steps where run_id=%s", (run,)).fetchone()[0] == 160


def test_billed_cost_from_openrouter_is_used(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setattr(LLM, "_raw", lambda self, req: Resp('{"n": 2}', cost=0.00123))
    LLM(run).structured("planner", "t", "p", Out)
    assert trace.run_cost(run) == pytest.approx(0.00123)


def test_tool_loop_openai_format(sandbox, make_run, monkeypatch):
    _, run = make_run()
    turns = iter([
        {"usage": {}, "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "list_tables", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "sweep_identifier", "arguments": "{bad json"}}]}}]},
        Resp("done")])
    seen = []
    monkeypatch.setattr(LLM, "_raw", lambda self, req: (seen.append(req), next(turns))[1])
    got = []
    used = LLM(run).tool_loop("discovery", "s", "g", [{"name": "list_tables", "description": "d",
                              "parameters": {"type": "OBJECT", "properties": {}}}], lambda n, a: got.append(n) or {"ok": 1})
    assert used == 2 and got == ["list_tables"]
    assert seen[0]["tools"][0]["function"]["parameters"]["type"] == "object"
    tool_msgs = [m for m in seen[1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"] and "not valid JSON" in tool_msgs[1]["content"]


def test_402_is_not_retried(sandbox, make_run, monkeypatch):
    _, run = make_run()
    calls = []

    def raw(self, req):
        calls.append(1)
        raise openrouter.APIError(402, "insufficient credits")
    monkeypatch.setattr(LLM, "_raw", raw)
    with pytest.raises(openrouter.APIError):
        LLM(run).structured("planner", "t", "p", Out)
    assert len(calls) == 1


def test_normalize_truncates_and_renormalizes():
    v = llmmod.normalize([3.0, 4.0, 12.0], 2)
    assert v == pytest.approx([0.6, 0.8])
