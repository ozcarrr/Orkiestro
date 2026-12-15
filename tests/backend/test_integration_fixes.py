"""Tests for changes made during Phase 3 integration: resolver veto, look-alike sweep, discovery stop rule."""

from tests.backend.conftest import FakeLLM
from orkiestro import agents, db, trace, worker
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


def test_rate_limit_per_visitor(sandbox, monkeypatch):
    from fastapi.testclient import TestClient
    from orkiestro import app as appmod
    monkeypatch.setitem(appmod.SEED, "state", "ready")
    monkeypatch.setenv("ORK_RATE_PER_HOUR", "2")
    monkeypatch.setattr(appmod, "_RECENT", {})
    c = TestClient(appmod.app)
    body = {"identifiers": {"email": "jane.doe@example.com"}, "regime": "GDPR"}
    a = {"x-forwarded-for": "203.0.113.9, 198.51.100.1"}       # forged left entry, proxy-added right entry
    got = [c.post("/api/requests", json=body, headers=a) for _ in range(3)]
    b = {"x-forwarded-for": "203.0.113.9, 198.51.100.2"}       # same forged entry, different real visitor
    got.append(c.post("/api/requests", json=body, headers=b))
    from orkiestro import db
    with db.pool().connection() as conn:                        # leave no queued jobs for later tests
        conn.execute("DELETE FROM orkiestro.jobs WHERE run_id = ANY(%s)", ([r.json()["run_id"] for r in got if r.status_code == 201],))
    assert [r.status_code for r in got] == [201, 201, 429, 201]


def test_key_limit_stops_run_without_retries(sandbox, make_run, monkeypatch):
    from orkiestro import openrouter
    _, run = make_run()
    llm = FakeLLM(run)
    calls = []

    def broke(*a, **k):
        calls.append(1)
        raise openrouter.APIError(402, "insufficient credits")
    monkeypatch.setattr(llm, "tool_loop", broke)
    worker.drain(llm)
    status, err = q("select status, error from orkiestro.runs where run_id=%s", run)[0]
    assert status == "budget_exceeded" and "budget is used up" in str(err) and len(calls) == 1


# ---- fixes from the Dec 15 adversarial review

def test_phone_in_checks_area_code():
    from orkiestro import tools
    for s in ["call 555-0100", "(555) 0100", "1-555-0100", "+1 555 0100", "5550100"]:
        assert tools.phone_in(s, "+1 555 0100"), s
    for s in ["(212) 555-0100", "+44 20 555 0100", "555-0101"]:
        assert not tools.phone_in(s, "+1 555 0100"), s


def test_legal_hold_only_where_a_hold_exists(sandbox):
    from orkiestro.agents import PlanItemDraft, postprocess
    draft = [PlanItemDraft(locator=l, action="retain_legal_hold", columns=[], reason="keep")
             for l in ("pg:sandbox.analytics_events:1", "pg:sandbox.invoices:1")]
    items = postprocess(draft, {d.locator: {} for d in draft}, {"sandbox.invoices": "tax records"}, lambda t: [])
    assert items["pg:sandbox.analytics_events:1"]["action"] == "delete_row"
    assert items["pg:sandbox.invoices:1"]["action"] == "retain_legal_hold"


def test_order_number_matches_whole_token_only(sandbox, make_run):
    from orkiestro import db
    with db.pool().connection() as c:   # ORD-10011 is not Jane's ORD-1001
        c.execute("INSERT INTO sandbox.support_tickets (id, customer_email, subject, body, created_at) "
                  "VALUES (9, NULL, 'Where', 'Order ORD-10011 is late', now())")
    _, run = make_run()
    llm = FakeLLM(run, discovery_calls=[("record_hit", {"locator": "pg:sandbox.support_tickets:9", "matched_value": "ORD-1001", "how_found": "x"})])
    llm.verdict_override = {"support_tickets:9": "uncertain"}
    worker.drain(llm)
    assert q("select verdict from orkiestro.hits where run_id=%s and locator='pg:sandbox.support_tickets:9'", run)[0][0] != "match"


def test_other_customers_key_is_decoy(sandbox, make_run):
    _, run = make_run()   # analytics event 3 carries Bob's customer_ref and hash
    llm = FakeLLM(run, discovery_calls=[("record_hit", {"locator": "pg:sandbox.analytics_events:3", "matched_value": "x", "how_found": "x"})])
    llm.verdict_override = {"analytics_events:3": "match"}
    worker.drain(llm)
    assert q("select verdict, decided_by from orkiestro.hits where run_id=%s and locator='pg:sandbox.analytics_events:3'", run)[0] == ("decoy", "rules")


def test_daily_budget_stops_a_running_run(sandbox, make_run, monkeypatch):
    from orkiestro import llm as llmmod
    _, earlier = make_run()
    _, run = make_run()
    trace.step(earlier, "system", "llm", "earlier spend today", {}, {}, 0, 0, 0.2, 0)
    monkeypatch.setenv("ORK_DAILY_BUDGET_USD", "0.10")
    monkeypatch.setattr(LLM, "_raw", lambda self, req: _Resp())
    import pytest
    try:
        with pytest.raises(llmmod.BudgetExceeded, match="daily budget"):
            LLM(run).generate("discovery", "t", {"messages": []})
        monkeypatch.setenv("ORK_DAILY_BUDGET_ENFORCE", "0")      # the eval harness
        LLM(run).generate("discovery", "t", {"messages": []})
    finally:
        q("delete from orkiestro.trace_steps where run_id = %s returning 1", earlier)


def test_late_reply_after_timeout_is_billed(sandbox, make_run):
    import time as _t
    from orkiestro import llm as llmmod
    _, run = make_run()
    late = {"usage": {"prompt_tokens": 5, "completion_tokens": 1, "cost": 0.004}, "choices": [{"message": {"content": "x"}}]}
    import pytest
    with pytest.raises(TimeoutError):
        llmmod._with_timeout(lambda: (_t.sleep(0.3), late)[1], 0.05, LLM(run)._late("t"))
    _t.sleep(0.6)
    assert trace.run_cost(run) == pytest.approx(0.004)


def test_request_identifiers_are_restricted(sandbox, monkeypatch):
    from fastapi.testclient import TestClient
    from orkiestro import app as appmod
    monkeypatch.setitem(appmod.SEED, "state", "ready")
    c = TestClient(appmod.app)
    post = lambda ids: c.post("/api/requests", json={"identifiers": ids, "regime": "GDPR"}).status_code  # noqa: E731
    assert post({"email": "jane.doe@example.com", "notes": "x"}) == 422
    assert post({"email": "jane.doe@example.com", "full_name": "x" * 201}) == 422
    assert post({"email": "someone@gmail.com"}) == 422                       # demo: no real personal data
    monkeypatch.setenv("ORK_DEMO_MODE", "0")
    monkeypatch.setenv("ORK_SIGNING_KEY", "x" * 44)          # outside demo mode a signing key is mandatory
    r = c.post("/api/requests", json={"identifiers": {"email": "someone@gmail.com"}, "regime": "GDPR"})
    from orkiestro import db
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM orkiestro.jobs WHERE run_id = %s", (r.json()["run_id"],))
    assert r.status_code == 201


def test_demo_isolation_one_run_at_a_time(sandbox, make_run, monkeypatch):
    from fastapi.testclient import TestClient
    from orkiestro import app as appmod
    monkeypatch.setitem(appmod.SEED, "state", "ready")
    monkeypatch.setenv("ORK_DEMO_ISOLATE", "1")
    resets = []
    monkeypatch.setattr(appmod, "seed_demo", lambda force=False: resets.append(force) or True)
    make_run()                                              # a queued run is in progress
    c = TestClient(appmod.app)
    body = {"identifiers": {"email": "jane.doe@example.com"}, "regime": "GDPR"}
    r = c.post("/api/requests", json=body)
    assert r.status_code == 429 and "in progress" in r.json()["error"] and resets == []
    assert c.post("/api/demo/reset").status_code == 429
    from orkiestro import db
    with db.pool().connection() as conn:
        conn.execute("UPDATE orkiestro.runs SET status = 'completed'")
    r = c.post("/api/requests", json=body)
    with db.pool().connection() as conn:
        conn.execute("DELETE FROM orkiestro.jobs WHERE run_id = %s", (r.json()["run_id"],))
    assert r.status_code == 201 and resets == [True]


def test_llm_cannot_match_row_without_subject_identifier(sandbox, make_run):
    """Test-split seed 142: the LLM matched other people's sessions (shared IP, wrong id). Such rows need a rule."""
    from orkiestro import db
    with db.pool().connection() as c:
        c.execute("INSERT INTO sandbox.web_sessions (id, session_key, ip_address, user_agent, started_at) VALUES "
                  "(5, 's_other', '192.0.2.10', 'Mozilla/5.0', now())")
        c.execute("INSERT INTO sandbox.support_tickets (id, customer_email, subject, body, created_at) VALUES "
                  "(8, NULL, 'Callback', 'Please call me on 555-0100 about my account.', now())")
    _, run = make_run()
    llm = FakeLLM(run, discovery_calls=[
        ("record_hit", {"locator": "pg:sandbox.web_sessions:5", "matched_value": "192.0.2.10", "how_found": "same IP"}),
        ("record_hit", {"locator": "pg:sandbox.support_tickets:8", "matched_value": "555-0100", "how_found": "phone"})])
    llm.verdict_override = {"web_sessions:5": "match", "support_tickets:8": "match"}
    worker.drain(llm)
    v = dict(q("select locator, verdict from orkiestro.hits where run_id=%s", run))
    assert v["pg:sandbox.web_sessions:5"] == "uncertain"
    assert v["pg:sandbox.support_tickets:8"] == "match"          # shows the subject's phone: the LLM may confirm it
