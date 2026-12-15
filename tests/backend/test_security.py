import psycopg
import pytest

from orkiestro import db, tools
from tests.backend.conftest import TEST_URL


def reader():
    return psycopg.connect(db.dsn("reader"), autocommit=True)


def test_reader_is_session_user_and_config(sandbox):
    with reader() as c:
        assert c.execute("select session_user, current_user").fetchone() == ("ork_reader", "ork_reader")
        assert c.execute("show statement_timeout").fetchone()[0] == "5s"
        assert c.execute("show default_transaction_read_only").fetchone()[0] == "on"
        assert c.execute("select count(*) from sandbox.customers").fetchone()[0] == 3


def test_reader_cannot_write_or_read_orkiestro(sandbox):
    with reader() as c:
        for q in ["insert into sandbox.customers (full_name, email) values ('x','y')",
                  "delete from sandbox.customers", "update sandbox.customers set full_name='x'",
                  "select * from orkiestro.runs", "select * from orkiestro.ledger",
                  "select orkiestro.plan_hash(gen_random_uuid())", "drop table sandbox.customers"]:
            with pytest.raises(psycopg.errors.Error):
                c.execute(q)


def test_set_config_role_escalation_fails(sandbox):
    with reader() as c:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("select set_config('role', 'orkiestro', false)")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute("set role orkiestro")
        assert c.execute("select session_user").fetchone()[0] == "ork_reader"


def test_executor_has_no_table_privileges(sandbox):
    with psycopg.connect(db.dsn("executor"), autocommit=True) as c:
        for q in ["select * from sandbox.customers", "select * from orkiestro.plan_items", "delete from sandbox.customers",
                  "insert into orkiestro.approvals values (gen_random_uuid(), 'x', 'y')"]:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(q)


def test_run_select_guards(sandbox):
    assert "error" in tools.run_select("select 1; select 2")
    assert "error" in tools.run_select("delete from sandbox.customers")
    assert "error" in tools.run_select("with x as (delete from sandbox.customers returning *) select * from x")
    assert tools.run_select("select 'a%b' as x")["rows"] == [["a%b"]]
    out = tools.run_select("select generate_series(1, 500)")
    assert len(out["rows"]) == 200 and out["truncated"]
    assert "error" in tools.run_select("select * from orkiestro.runs")
    assert "error" in tools.run_select("select * from nope")
    # unqualified names resolve to the sandbox, and the setting does not leak to the next use of the connection
    assert tools.run_select("select count(*) from customers")["rows"][0][0] >= 1
    assert "error" in tools.run_select("select * from runs")
    from orkiestro import db
    with db.pool("reader").connection() as c:
        assert c.execute("select current_setting('search_path')").fetchone()[0] != "sandbox"


def test_sweep_and_vector(sandbox):
    out = tools.sweep_identifier("JANE.DOE@example.com")
    locs = {m["locator"] for m in out["matches"]}
    assert {"pg:sandbox.customers:1", "pg:sandbox.invoices:1", "pg:sandbox.support_tickets:1"} <= locs
    assert tools.sweep_identifier("%%")["matches"] == []
    res = tools.vector_search([1.0] + [0.0] * 767, 2)["results"]
    assert res[0]["similarity"] == 1.0
