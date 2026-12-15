"""Tests for changes made during Phase 3 integration: resolver veto, look-alike sweep, discovery stop rule."""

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


def _Resp():
    return {"usage": {"prompt_tokens": 10, "completion_tokens": 1}, "choices": [{"message": {
        "role": "assistant", "content": None,
        "tool_calls": [{"id": "x", "type": "function", "function": {"name": "list_tables", "arguments": "{}"}}]}}]}


def test_tool_loop_stops_when_idle(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setattr(LLM, "_raw", lambda self, req: _Resp())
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
    assert cost_of(1_000_000, 0, "google/gemini-3.1-flash-lite") == pytest.approx(0.25)
    assert cost_of(0, 1_000_000, "google/gemini-3.5-flash-lite") == pytest.approx(2.50)
    monkeypatch.setenv("ORK_MODEL", "google/gemini-3.5-flash-lite")
    assert cost_of(1_000_000, 0) == pytest.approx(0.30)
    with pytest.raises(KeyError):
        cost_of(1, 1, "unknown-model")


def test_daily_budget_blocks_new_requests(sandbox, monkeypatch):
    from fastapi.testclient import TestClient
    from orkiestro import app as appmod
    monkeypatch.setitem(appmod.SEED, "state", "ready")
    monkeypatch.setenv("ORK_DAILY_BUDGET_USD", "0")
    r = TestClient(appmod.app).post("/api/requests", json={"identifiers": {"email": "jane.doe@example.com"}, "regime": "GDPR"})
    assert r.status_code == 429 and "daily demo budget" in r.json()["error"]


def test_phone_pattern_matches_formats_not_longer_numbers():
    import re
    from orkiestro import tools
    rx = re.compile(tools.phone_pattern("+1 555 0100").replace("[^0-9]", r"\D"))
    for s in ["call 555-0100 today", "(555) 0100", "555.0100", "my number: 5550100.", "+1 555 0100"]:
        assert rx.search(s), s
    for s in ["555-0101", "15550100999", "ORD-5550100123", "555-0200"]:
        assert not rx.search(s), s
    assert tools.phone_pattern("12-34") is None


def test_mailbox_rules_and_different_email_veto(sandbox, make_run):
    from orkiestro import agents, db
    assert agents.canon_email(" Jane.Doe+News@Example.com ") == "jane.doe@example.com"
    with db.pool().connection() as c:
        c.execute("INSERT INTO sandbox.newsletter_subscribers (id, email, list_name, subscribed_at) VALUES "
                  "(10, 'Jane.Doe+news@example.com', 'deals', now()), (11, 'bob.roe@example.com', 'deals', now()), "
                  "(12, 'jane.dpe@example.com', 'deals', now())")
    _, run = make_run()
    llm = FakeLLM(run, discovery_calls=[
        ("record_hit", {"locator": f"pg:sandbox.newsletter_subscribers:{i}", "matched_value": "x", "how_found": "variant"})
        for i in (10, 11, 12)])
    llm.verdict_override = {"newsletter": "match"}  # the LLM would call every one of them a match
    worker.drain(llm)
    v = {loc: (verdict, by) for loc, verdict, by in q("select locator, verdict, decided_by from orkiestro.hits where run_id=%s", run)}
    assert v["pg:sandbox.newsletter_subscribers:10"] == ("match", "rules")     # same mailbox up to case and +tag
    assert v["pg:sandbox.newsletter_subscribers:11"] == ("decoy", "rules")     # another customer's email
    assert v["pg:sandbox.newsletter_subscribers:12"][0] == "uncertain"         # near-miss email: LLM match vetoed
    planned = {r[0] for r in q("""select pi.locator from orkiestro.plan_items pi join orkiestro.plans p using (plan_id)
                                  where p.run_id=%s""", run)}
    assert "pg:sandbox.newsletter_subscribers:10" in planned
    assert not planned & {"pg:sandbox.newsletter_subscribers:11", "pg:sandbox.newsletter_subscribers:12"}


def test_session_matched_through_shared_key(sandbox, make_run):
    from orkiestro import db
    with db.pool().connection() as c:
        c.execute("UPDATE sandbox.analytics_events SET session_key = 's_jane' WHERE id = 2")   # Jane's event (cus_000001)
        c.execute("UPDATE sandbox.analytics_events SET session_key = 's_bob' WHERE id = 3")    # Bob's event
        c.execute("INSERT INTO sandbox.web_sessions (id, session_key, ip_address, user_agent, started_at) VALUES "
                  "(1, 's_jane', '192.0.2.10', 'UA', now()), (2, 's_bob', '192.0.2.11', 'UA', now())")
    _, run = make_run()
    llm = FakeLLM(run, discovery_calls=[
        ("record_hit", {"locator": f"pg:sandbox.web_sessions:{i}", "matched_value": "x", "how_found": "session"}) for i in (1, 2)])
    llm.verdict_override = {"web_sessions": "uncertain"}   # the LLM alone cannot tell from an IP and a user agent
    worker.drain(llm)
    v = {loc: (verdict, by) for loc, verdict, by in q("select locator, verdict, decided_by from orkiestro.hits where run_id=%s", run)}
    assert v["pg:sandbox.web_sessions:1"] == ("match", "rules")
    assert v["pg:sandbox.web_sessions:2"][0] != "match"
