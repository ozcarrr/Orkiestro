import pytest
from google.genai import errors
from pydantic import BaseModel

from orkiestro import llm as llmmod, trace
from orkiestro.llm import BudgetExceeded, LLM, StepError


class Resp:
    def __init__(self, text="", fcs=None):
        self.text, self.function_calls = text, fcs or []

        class U:
            prompt_token_count, candidates_token_count, thoughts_token_count = 1000, 200, 0
        self.usage_metadata = U()


class Out(BaseModel):
    n: int


def steps(run, kind):
    from orkiestro import db
    with db.pool().connection() as c:
        return c.execute("select summary from orkiestro.trace_steps where run_id=%s and kind=%s order by seq", (run, kind)).fetchall()


def test_retry_then_success_and_cost(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setattr(llmmod, "_sleep", lambda s: None)
    seq = iter([errors.APIError(429, {"error": {"message": "slow down"}}), errors.APIError(503, {"error": {"message": "x"}}), Resp('{"n": 3}')])

    def raw(self, contents, cfg):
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

    def raw(self, contents, cfg):
        calls.append(1)
        raise errors.APIError(500, {"error": {"message": "down"}})
    monkeypatch.setattr(LLM, "_raw", raw)
    with pytest.raises(errors.APIError):
        LLM(run).structured("planner", "t", "p", Out)
    assert len(calls) == 5 and len(steps(run, "retry")) == 4 and len(steps(run, "error")) == 1


def test_non_retryable_not_retried(sandbox, make_run, monkeypatch):
    _, run = make_run()
    calls = []

    def raw(self, contents, cfg):
        calls.append(1)
        raise errors.APIError(400, {"error": {"message": "bad"}})
    monkeypatch.setattr(LLM, "_raw", raw)
    with pytest.raises(errors.APIError):
        LLM(run).structured("planner", "t", "p", Out)
    assert len(calls) == 1


def test_repair_call(sandbox, make_run, monkeypatch):
    _, run = make_run()
    seq = iter([Resp('{"n": "abc"}'), Resp('{"n": 7}')])
    prompts = []

    def raw(self, contents, cfg):
        prompts.append(contents)
        return next(seq)
    monkeypatch.setattr(LLM, "_raw", raw)
    assert LLM(run).structured("planner", "t", "p", Out).n == 7
    assert "failed validation" in prompts[1]


def test_repair_fails_once(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setattr(LLM, "_raw", lambda self, c, cfg: Resp("nope"))
    with pytest.raises(StepError):
        LLM(run).structured("planner", "t", "p", Out)


def test_budget_exceeded(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setenv("ORK_RUN_BUDGET_USD", "0.0001")
    monkeypatch.setattr(LLM, "_raw", lambda self, c, cfg: Resp('{"n": 1}'))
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
