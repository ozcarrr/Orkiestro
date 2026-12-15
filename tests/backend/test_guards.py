import uuid

import psycopg
import pytest

from orkiestro import agents, db, pipeline


def owner():
    return db.pool().connection()


def make_plan(items):
    """items: [(locator, action, columns)] -> (plan_id, [item_id])"""
    with owner() as c:
        rid = c.execute("insert into orkiestro.requests (identifiers, regime, due_at) values ('{}', 'GDPR', now()) returning id").fetchone()[0]
        run = c.execute("insert into orkiestro.runs (request_id) values (%s) returning run_id", (rid,)).fetchone()[0]
        plan = c.execute("insert into orkiestro.plans (run_id) values (%s) returning plan_id", (run,)).fetchone()[0]
        ids = [c.execute("""insert into orkiestro.plan_items (plan_id, locator, action, columns, added_by, idempotency_key)
                            values (%s,%s,%s,%s,'rule',%s) returning id""", (plan, loc, act, cols, str(uuid.uuid4()))).fetchone()[0]
               for loc, act, cols in items]
    return plan, ids, run


def approve_raw(plan):
    with owner() as c:
        h = c.execute("select orkiestro.plan_hash(%s)", (plan,)).fetchone()[0]
        c.execute("insert into orkiestro.approvals (plan_id, approved_by, plan_sha256) values (%s,'t',%s)", (plan, h))


def apply(item):
    with db.pool("executor").connection() as c:
        return c.execute("select orkiestro.apply_plan_item(%s)", (item,)).fetchone()[0]


def count(q):
    with owner() as c:
        return c.execute(q).fetchone()[0]


def test_refuses_before_approval(sandbox):
    plan, (item,), _ = make_plan([("pg:sandbox.analytics_events:1", "delete_row", [])])
    with pytest.raises(psycopg.errors.Error, match="plan not approved"):
        apply(item)
    assert count("select count(*) from sandbox.analytics_events") == 3


def test_refuses_after_plan_altered(sandbox):
    plan, (item,), _ = make_plan([("pg:sandbox.analytics_events:1", "delete_row", [])])
    approve_raw(plan)
    with owner() as c:   # tamper: retarget the approved item
        c.execute("update orkiestro.plan_items set locator='pg:sandbox.analytics_events:3' where id=%s", (item,))
    with pytest.raises(psycopg.errors.Error, match="changed after approval"):
        apply(item)
    assert count("select count(*) from sandbox.analytics_events") == 3
    with owner() as c:   # tamper: extra item added after approval
        c.execute("update orkiestro.plan_items set locator='pg:sandbox.analytics_events:1' where id=%s", (item,))
        c.execute("insert into orkiestro.plan_items (plan_id, locator, action, added_by, idempotency_key) values (%s,'pg:sandbox.customers:3','delete_row','rule','x')", (plan,))
    with pytest.raises(psycopg.errors.Error, match="changed after approval"):
        apply(item)


def test_executes_idempotently_and_only_sandbox(sandbox):
    plan, ids, _ = make_plan([("pg:sandbox.analytics_events:1", "delete_row", []),
                              ("pg:sandbox.customers:1", "redact_columns", ["full_name", "email", "phone", "birth_date"]),
                              ("pg:sandbox.invoices:1", "retain_legal_hold", [])])
    approve_raw(plan)
    assert [apply(i) for i in ids] == ["applied"] * 3
    assert [apply(i) for i in ids] == ["already_done"] * 3
    assert count("select count(*) from sandbox.analytics_events") == 2
    with owner() as c:
        row = c.execute("select full_name, email, phone, birth_date from sandbox.customers where id=1").fetchone()
        assert row == ("[redacted]", "redacted-1@invalid.example", None, None)
        assert c.execute("select billing_name from sandbox.invoices where id=1").fetchone()[0] == "Jane Doe"
    assert count("select count(*) from orkiestro.ledger") >= 3


def test_apply_rejects_bad_targets(sandbox):
    plan, ids, _ = make_plan([("pg:orkiestro.runs:1", "delete_row", []), ("pg:sandbox.nope:1", "delete_row", []),
                              ("pg:sandbox.customers:1", "redact_columns", ["id"])])
    approve_raw(plan)
    for i in ids:
        with pytest.raises(psycopg.errors.Error):
            apply(i)


def test_ledger_chain_and_append_only(sandbox):
    plan, ids, _ = make_plan([("pg:sandbox.analytics_events:1", "delete_row", []), ("pg:sandbox.analytics_events:2", "delete_row", [])])
    approve_raw(plan)
    for i in ids:
        apply(i)
    assert count("select orkiestro.verify_ledger()") is None
    with owner() as c:
        n = c.execute("select count(*) from orkiestro.ledger").fetchone()[0]
        assert n >= 2
        first = c.execute("select prev_hash from orkiestro.ledger order by seq limit 1").fetchone()[0]
        assert first == "0" * 64
    for q in ["update orkiestro.ledger set entry='{}'", "delete from orkiestro.ledger", "truncate orkiestro.ledger"]:
        with owner() as c:
            with pytest.raises(psycopg.errors.Error):
                c.execute(q)
    # tampering behind the triggers (as superuser) is detected by the chain check
    with psycopg.connect(db.dsn("owner")) as c:
        c.execute("set session_replication_role = replica")
        c.execute("alter table orkiestro.ledger disable trigger user")
        try:
            c.execute("grant update on orkiestro.ledger to current_user")
            c.execute("update orkiestro.ledger set entry = '{\"x\": 1}' where seq = (select min(seq) from orkiestro.ledger)")
            assert c.execute("select orkiestro.verify_ledger()").fetchone()[0] is not None
        finally:
            c.rollback()
    assert count("select orkiestro.verify_ledger()") is None


def test_functions_not_public(sandbox):
    with owner() as c:
        n = c.execute("""select count(*) from pg_proc p join pg_namespace s on s.oid = p.pronamespace
                         where s.nspname='orkiestro' and has_function_privilege('public', p.oid, 'EXECUTE')""").fetchone()[0]
        assert n == 0
        assert c.execute("select has_function_privilege('ork_executor', 'orkiestro.apply_plan_item(uuid)', 'EXECUTE')").fetchone()[0]
        assert not c.execute("select has_function_privilege('ork_executor', 'orkiestro.plan_hash(uuid)', 'EXECUTE')").fetchone()[0]


class D:
    def __init__(self, locator, action, columns=(), reason="r"):
        self.locator, self.action, self.columns, self.reason = locator, action, list(columns), reason


def test_planner_postprocess_rules(sandbox):
    matched = {l: {} for l in ["pg:sandbox.customers:1", "pg:sandbox.orders:1", "pg:sandbox.order_items:1", "pg:sandbox.invoices:1",
                               "pg:sandbox.support_tickets:2", "pg:sandbox.analytics_events:1", "pg:sandbox.doc_chunks:2"]}
    draft = [D("pg:sandbox.customers:1", "delete_row"), D("pg:sandbox.orders:1", "delete_row"), D("pg:sandbox.invoices:1", "delete_row"),
             D("pg:sandbox.support_tickets:2", "redact_columns", ["body", "bogus"]),
             D("pg:sandbox.analytics_events:1", "delete_row"),
             D("pg:sandbox.customers:3", "delete_row"),                       # not a matched hit: dropped
             D("pg:sandbox.doc_chunks:2", "delete_row")]                      # wrong action for a chunk: corrected
    holds = {"sandbox.invoices": "tax records"}
    items = agents.postprocess(draft, matched, holds, lambda tl: ["pg:sandbox.doc_chunks:2", "pg:sandbox.doc_chunks:99"])
    assert "pg:sandbox.customers:3" not in items
    assert items["pg:sandbox.invoices:1"]["action"] == "retain_legal_hold" and items["pg:sandbox.invoices:1"]["added_by"] == "rule"
    assert items["pg:sandbox.orders:1"]["action"] == "redact_columns" and "shipping_name" in items["pg:sandbox.orders:1"]["columns"]
    assert items["pg:sandbox.customers:1"]["action"] == "redact_columns" and "email" in items["pg:sandbox.customers:1"]["columns"]
    assert items["pg:sandbox.order_items:1"]["action"] == "delete_row" and items["pg:sandbox.order_items:1"]["added_by"] == "rule"
    t = items["pg:sandbox.support_tickets:2"]
    assert t["action"] == "redact_columns" and t["columns"] == ["body"] and t["added_by"] == "rule"  # columns were corrected by code
    assert items["pg:sandbox.doc_chunks:2"]["action"] == "delete_chunk"
    assert items["pg:sandbox.doc_chunks:99"]["action"] == "delete_chunk" and items["pg:sandbox.doc_chunks:99"]["added_by"] == "rule"
    assert items["pg:sandbox.analytics_events:1"]["added_by"] == "llm"
