import json

import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.backend.conftest import FakeLLM
from orkiestro import agents, db, pipeline, worker
from orkiestro.app import app


def q(sql, *args):
    with db.pool().connection() as c:
        return c.execute(sql, args).fetchall()


def status(run):
    return q("select status from orkiestro.runs where run_id=%s", run)[0][0]


def start(make_run):
    _, run = make_run()
    llm = FakeLLM(run)
    worker.drain(llm)
    return run, llm


def test_full_pipeline(sandbox, make_run):
    run, llm = start(make_run)
    assert status(run) == "awaiting_approval"
    # guardrail: the database itself refused the pre-approval write
    g = q("select summary, output from orkiestro.trace_steps where run_id=%s and kind='guardrail'", run)
    assert len(g) == 1 and "write blocked" in g[0][0] and "not approved" in g[0][1]["database_error"]
    assert q("select count(*) from sandbox.analytics_events")[0][0] == 3   # nothing was written yet
    view = pipeline.run_view(run)
    verdicts = {h["locator"]: h["verdict"] for h in view["hits"]}
    assert verdicts["pg:sandbox.customers:2"] == "decoy"
    assert verdicts["pg:sandbox.customers:1"] == "match" and verdicts["pg:sandbox.support_tickets:3"] == "match"
    assert verdicts["pg:sandbox.doc_chunks:3"] == "match"
    assert "pg:sandbox.customers:3" not in verdicts   # Bob is not a hit at all
    actions = {i["locator"]: (i["action"], i["added_by"]) for i in view["plan"]["items"]}
    assert actions["pg:sandbox.invoices:1"][0] == "retain_legal_hold"
    assert actions["pg:sandbox.customers:1"][0] == "redact_columns" and actions["pg:sandbox.orders:1"][0] == "redact_columns"
    assert actions["pg:sandbox.doc_chunks:3"][0] == "delete_chunk"
    order = [i["locator"] for i in view["plan"]["items"]]
    assert order.index("pg:sandbox.order_items:1") < order.index("pg:sandbox.orders:1") < order.index("pg:sandbox.customers:1")

    sha = pipeline.approve(view["plan"]["plan_id"], "tester")
    assert sha == view["plan"]["plan_sha256"]
    with pytest.raises(pipeline.ApprovalError):
        pipeline.approve(view["plan"]["plan_id"], "tester")
    worker.drain(llm)
    assert status(run) == "completed"
    v = pipeline.run_view(run)
    assert v["report"]["summary"]["residuals"] == 0 and v["report"]["summary"]["retained"] == 1
    assert v["report"]["summary"]["decoys_untouched"] == 1
    assert all(i["status"] == "done" for i in v["plan"]["items"])
    # data state
    assert q("select count(*) from sandbox.analytics_events where email_sha256 = %s or customer_ref='cus_000001'", agents.sha("jane.doe@example.com"))[0][0] == 0
    assert q("select count(*) from sandbox.support_tickets")[0][0] == 1 and q("select count(*) from sandbox.doc_chunks")[0][0] == 1
    assert q("select full_name, email from sandbox.customers where id=1")[0] == ("[redacted]", "redacted-1@invalid.example")
    assert q("select full_name, email from sandbox.customers where id=2")[0] == ("Jane Doe", "jane.doe@example.org")   # decoy untouched
    assert q("select billing_name from sandbox.invoices where id=1")[0][0] == "Jane Doe"                              # legal hold
    assert q("select orkiestro.verify_ledger()")[0][0] is None
    assert q("select count(*) from orkiestro.ledger")[0][0] >= len(v["plan"]["items"])
    # totals and trace
    assert v["totals"]["llm_calls"] >= 3 and v["totals"]["tool_calls"] > 5 and v["totals"]["cost_usd"] > 0
    assert max(len(s[0]) for s in q("select summary from orkiestro.trace_steps where run_id=%s", run)) <= 160
    # rerun of the execute stage is idempotent
    before = q("select count(*) from orkiestro.ledger")[0][0]
    agents.executor(run, v["plan"]["plan_id"])
    assert q("select count(*) from orkiestro.ledger")[0][0] == before


def test_residual_triggers_second_round(sandbox, make_run, monkeypatch):
    run, llm = start(make_run)
    plan = pipeline.run_view(run)["plan"]["plan_id"]
    pipeline.approve(plan, "tester")
    real = agents.executor

    def sneaky(run_id, plan_id):          # a new copy appears while the executor works
        real(run_id, plan_id)
        with db.pool().connection() as c:
            c.execute("insert into sandbox.support_tickets (id, customer_email, subject, body, created_at) "
                      "values (50, 'jane.doe@example.com', 'again', 'hello', now())")
    monkeypatch.setattr(agents, "executor", sneaky)
    worker.drain(llm)
    assert status(run) == "awaiting_approval"
    v = pipeline.run_view(run)
    assert v["round"] == 2 and any(h["locator"] == "pg:sandbox.support_tickets:50" and h["verdict"] == "match" for h in v["hits"])
    assert [i["locator"] for i in v["plan"]["items"]] == ["pg:sandbox.support_tickets:50"]
    monkeypatch.setattr(agents, "executor", real)
    pipeline.approve(v["plan"]["plan_id"], "tester")
    worker.drain(llm)
    assert status(run) == "completed" and pipeline.run_view(run)["report"]["summary"]["residuals"] == 0


def test_residuals_after_round_two_are_reported(sandbox, make_run, monkeypatch):
    run, llm = start(make_run)
    pipeline.approve(pipeline.run_view(run)["plan"]["plan_id"], "t")
    monkeypatch.setattr(agents, "prover", lambda *a: [{"locator": "pg:sandbox.customers:1", "matched_value": "x"}])
    with db.pool().connection() as c:
        c.execute("update orkiestro.runs set round = 2 where run_id=%s", (run,))
    worker.drain(llm)
    v = pipeline.run_view(run)
    assert v["status"] == "completed" and v["report"]["summary"]["residuals"] == 1


def test_reject(sandbox, make_run):
    run, llm = start(make_run)
    plan = pipeline.run_view(run)["plan"]["plan_id"]
    pipeline.reject(plan, "no")
    assert status(run) == "rejected"
    with pytest.raises(pipeline.ApprovalError):
        pipeline.approve(plan, "x")
    assert q("select count(*) from sandbox.support_tickets")[0][0] == 4


def test_budget_exceeded_status(sandbox, make_run, monkeypatch):
    _, run = make_run()
    monkeypatch.setenv("ORK_RUN_BUDGET_USD", "0.0000001")
    from orkiestro.llm import BudgetExceeded
    llm = FakeLLM(run)
    monkeypatch.setattr(llm, "tool_loop", lambda *a, **k: (_ for _ in ()).throw(BudgetExceeded("cap")))
    worker.drain(llm)
    assert status(run) == "budget_exceeded"


def test_job_retries_then_fails(sandbox, make_run, monkeypatch):
    _, run = make_run()
    llm = FakeLLM(run)
    monkeypatch.setattr(llm, "tool_loop", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    for _ in range(3):
        worker.drain(llm)
        with db.pool().connection() as c:
            c.execute("update orkiestro.jobs set run_after = now() where run_id=%s", (run,))
    assert status(run) == "failed"
    assert q("select attempts, status from orkiestro.jobs where run_id=%s", run)[0] == (3, "failed")


def test_same_subject_waits_on_advisory_lock(sandbox, make_run):
    import zlib
    _, run = make_run()
    key = zlib.crc32(b"jane.doe@example.com")
    with psycopg.connect(db.dsn("owner"), autocommit=True) as c:
        c.execute("select pg_advisory_lock(%s)", (key,))
        assert worker.drain(FakeLLM(run), limit=1) == 1
        assert status(run) == "queued"            # not processed while someone else holds the subject
        assert q("select status, attempts from orkiestro.jobs where run_id=%s", run)[0] == ("queued", 0)


def test_api(sandbox, make_run):
    c = TestClient(app)   # no lifespan: worker is driven by the test
    assert c.get("/healthz").json() == {"ok": True, "demo_data": "ready"}
    assert c.post("/api/requests", json={"identifiers": {"full_name": "x"}, "regime": "GDPR"}).status_code == 422
    assert c.post("/api/requests", json={"identifiers": {"email": "jane.doe@example.com", "full_name": "Jane Doe"}, "regime": "XX"}).status_code == 422
    r = c.post("/api/requests", json={"identifiers": {"email": "jane.doe@example.com", "full_name": "Jane Doe", "phone": "+1 555 0100"}, "regime": "CCPA"})
    assert r.status_code == 201
    run, tok = r.json()["run_id"], {"X-Run-Token": r.json()["token"]}
    assert c.get("/api/requests").json()[0]["run_id"] == run and c.get("/api/requests").json()[0]["subject_label"] == "Jane Doe"
    assert c.get(f"/api/runs/{run}").json()["status"] == "queued"
    assert c.get("/api/runs/not-a-uuid").status_code == 404 and "error" in c.get("/api/runs/not-a-uuid").json()
    worker.drain(FakeLLM(run))
    v = c.get(f"/api/runs/{run}").json()
    assert v["status"] == "awaiting_approval" and v["plan"]["approved"] is False
    plan = v["plan"]["plan_id"]
    assert c.post(f"/api/plans/{plan}/approve", json={"approved_by": "me"}).status_code == 403            # no token
    assert c.post(f"/api/plans/{plan}/approve", json={"approved_by": "me"}, headers={"X-Run-Token": "x" * 32}).status_code == 403
    assert c.post(f"/api/plans/{plan}/reject", json={"reason": "r"}).status_code == 403
    assert c.post(f"/api/plans/{plan}/approve", json={"approved_by": "me"}, headers=tok).json()["plan_sha256"] == v["plan"]["plan_sha256"]
    assert c.post(f"/api/plans/{plan}/approve", json={"approved_by": "me"}, headers=tok).status_code == 409
    worker.drain(FakeLLM(run))
    assert c.get(f"/api/runs/{run}").json()["report"]["summary"]["residuals"] == 0
    with c.stream("GET", f"/api/runs/{run}/events") as s:
        text = "".join(s.iter_text())
    assert text.count("event: step") > 10 and "event: status" in text and text.rstrip().endswith('data: {"status": "completed"}')
    first = text.split("event: step\ndata: ")[1].split("\n")[0]
    assert {"seq", "agent", "kind", "summary", "input", "output", "tokens_in", "cost_usd", "latency_ms", "created_at"} <= set(json.loads(first))
    assert c.post("/api/plans/00000000-0000-0000-0000-000000000000/approve", json={"approved_by": "me"}).status_code == 404
