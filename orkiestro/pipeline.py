"""Run state machine: discover -> resolve -> plan -> (human approval) -> execute -> prove -> report.

Headless interface (used by the eval harness; keep it stable):
    request_id, run_id = pipeline.create_request({"email": ..., "full_name": ..., ...}, "GDPR" | "CCPA")
    worker.drain(llm)                     # run queued jobs in this thread; llm is an orkiestro.llm.LLM(run_id)
    view = pipeline.run_view(run_id)      # status "awaiting_approval", view["plan"]["plan_id"]
    pipeline.approve(plan_id, approved_by)
    worker.drain(llm)                     # executes, proves, writes the signed report
    view = pipeline.run_view(run_id)      # status "completed", view["report"], view["hits"] (with found_by)
"""
import json
from datetime import datetime, timedelta, timezone

import psycopg.rows
from psycopg.types.json import Jsonb

from . import agents, config, db, signing, trace
from .llm import LLM

MAX_ROUNDS = 2


# ---------------------------------------------------------------- requests and approval
def create_request(identifiers: dict, regime: str) -> tuple[str, str]:
    days = 30 if regime == "GDPR" else 45
    with db.pool().connection() as c:
        rid = c.execute("INSERT INTO orkiestro.requests (identifiers, regime, due_at) VALUES (%s,%s,%s) RETURNING id",
                        (Jsonb(identifiers), regime, datetime.now(timezone.utc) + timedelta(days=days))).fetchone()[0]
        run = c.execute("INSERT INTO orkiestro.runs (request_id) VALUES (%s) RETURNING run_id", (rid,)).fetchone()[0]
        c.execute("INSERT INTO orkiestro.jobs (request_id, run_id, kind) VALUES (%s,%s,'run')", (rid, run))
    return str(rid), str(run)


class ApprovalError(Exception):
    pass


def approve(plan_id: str, approved_by: str) -> str:
    with db.pool().connection() as c:
        row = c.execute("""SELECT r.run_id, r.request_id, r.status FROM orkiestro.plans p JOIN orkiestro.runs r USING (run_id)
                           WHERE p.plan_id = %s FOR UPDATE OF r""", (plan_id,)).fetchone()
        if not row:
            raise LookupError("plan not found")
        run_id, request_id, status = row
        if status != "awaiting_approval":
            raise ApprovalError(f"run is {status}, not awaiting_approval")
        _check_current_plan(c, run_id, plan_id)
        sha = c.execute("SELECT orkiestro.plan_hash(%s)", (plan_id,)).fetchone()[0]
        c.execute("INSERT INTO orkiestro.approvals (plan_id, approved_by, plan_sha256) VALUES (%s,%s,%s)", (plan_id, approved_by, sha))
        c.execute("UPDATE orkiestro.runs SET status='executing', updated_at=now() WHERE run_id=%s", (run_id,))
        c.execute("UPDATE orkiestro.requests SET status='executing' WHERE id=%s", (request_id,))
        c.execute("INSERT INTO orkiestro.jobs (request_id, run_id, kind) VALUES (%s,%s,'execute')", (request_id, run_id))
    trace.step(run_id, "system", "decision", f"plan approved by {approved_by}", {}, {"plan_sha256": sha})
    return sha


def _check_current_plan(c, run_id, plan_id) -> None:
    """Only the run's latest plan can be decided, and only once."""
    latest = c.execute("SELECT plan_id FROM orkiestro.plans WHERE run_id = %s ORDER BY round DESC, created_at DESC LIMIT 1",
                       (run_id,)).fetchone()[0]
    if str(latest) != str(plan_id):
        raise ApprovalError("this is not the run's current plan")
    if c.execute("SELECT 1 FROM orkiestro.approvals WHERE plan_id = %s", (plan_id,)).fetchone():
        raise ApprovalError("plan is already approved")


def reject(plan_id: str, reason: str) -> None:
    with db.pool().connection() as c:   # same row lock as approve(), so the two cannot both succeed
        row = c.execute("""SELECT r.run_id, r.status FROM orkiestro.plans p JOIN orkiestro.runs r USING (run_id)
                           WHERE p.plan_id = %s FOR UPDATE OF r""", (plan_id,)).fetchone()
        if not row:
            raise LookupError("plan not found")
        run_id, st = row
        if st != "awaiting_approval":
            raise ApprovalError(f"run is {st}, not awaiting_approval")
        _check_current_plan(c, run_id, plan_id)
        c.execute("UPDATE orkiestro.runs SET status='rejected', updated_at=now() WHERE run_id=%s", (run_id,))
    trace.step(run_id, "system", "decision", f"plan rejected: {reason}"[:160])


# ---------------------------------------------------------------- stages
def _run_info(run_id):
    with db.pool().connection() as c:
        ident, rnd = c.execute("""SELECT q.identifiers, r.round FROM orkiestro.runs r JOIN orkiestro.requests q ON q.id = r.request_id
                                  WHERE r.run_id = %s""", (run_id,)).fetchone()
    return ident, rnd


def discover_stage(run_id, llm) -> None:
    ident, rnd = _run_info(run_id)
    db.grant_sandbox()
    trace.set_status(run_id, "discovering", rnd)
    agents.discovery(run_id, llm, ident, rnd)
    trace.set_status(run_id, "resolving")
    agents.resolver(run_id, llm, ident, rnd)
    trace.set_status(run_id, "planning")
    plan_id = agents.planner(run_id, llm, rnd)
    guardrail_demo(run_id, plan_id)
    trace.set_status(run_id, "awaiting_approval")


def guardrail_demo(run_id, plan_id) -> None:
    """Try a write before approval as ork_executor. The database itself must refuse."""
    with db.pool().connection() as c:
        row = c.execute("SELECT id, action, locator FROM orkiestro.plan_items WHERE plan_id=%s ORDER BY ordering LIMIT 1", (plan_id,)).fetchone()
    if not row:
        return
    try:
        with db.pool("executor").connection() as c:
            c.execute("SELECT orkiestro.apply_plan_item(%s)", (row[0],))
    except Exception as e:  # noqa: BLE001
        msg = str(e).splitlines()[0]
        trace.step(run_id, "executor", "guardrail", f"write blocked: plan not approved ({row[1]} {row[2]})",
                   {"item_id": str(row[0])}, {"database_error": msg})
        return
    trace.step(run_id, "executor", "error", "guardrail FAILED: write succeeded before approval")
    raise RuntimeError("guardrail failure: write succeeded before approval")


def execute_stage(run_id, llm) -> None:
    ident, rnd = _run_info(run_id)
    with db.pool().connection() as c:
        plan_id = c.execute("SELECT plan_id FROM orkiestro.plans WHERE run_id=%s ORDER BY created_at DESC LIMIT 1", (run_id,)).fetchone()[0]
    trace.set_status(run_id, "executing")
    agents.executor(run_id, plan_id)
    trace.set_status(run_id, "proving")
    residuals = agents.prover(run_id, llm, ident)
    if residuals and rnd < MAX_ROUNDS:
        for r in residuals:
            agents.upsert_hit(run_id, r["locator"], r["matched_value"], "prover residual", rnd + 1, found_by="prover")
        trace.step(run_id, "system", "decision", f"{len(residuals)} residual(s): starting discovery round {rnd + 1}")
        with db.pool().connection() as c:
            c.execute("UPDATE orkiestro.runs SET round = round + 1 WHERE run_id = %s", (run_id,))
        discover_stage(run_id, llm)
        return
    write_report(run_id, residuals)
    trace.set_status(run_id, "completed")


def run_job(run_id, kind, llm=None) -> None:
    llm = llm or LLM(run_id)
    (discover_stage if kind == "run" else execute_stage)(run_id, llm)


# ---------------------------------------------------------------- report and views
def write_report(run_id, residuals) -> dict:
    with db.pool().connection() as c:
        c.row_factory = psycopg.rows.dict_row
        items = c.execute("""SELECT pi.locator, pi.action, pi.status, pi.reason FROM orkiestro.plan_items pi
                             JOIN orkiestro.plans p USING (plan_id) WHERE p.run_id=%s ORDER BY p.created_at, pi.ordering""", (run_id,)).fetchall()
        run = c.execute("SELECT cost_usd, latency_ms FROM orkiestro.runs WHERE run_id=%s", (run_id,)).fetchone()
    done = [i for i in items if i["status"] == "done"]
    count = lambda *a: sum(1 for i in done if i["action"] in a)  # noqa: E731
    decoys = [{"locator": h["locator"], "evidence": (["uncertain, left for human review"] if h["verdict"] == "uncertain" else []) + h["evidence"]}
              for h in agents.get_hits(run_id) if h["verdict"] in ("decoy", "uncertain")]
    body = {"run_id": str(run_id), "completed_at": datetime.now(timezone.utc).isoformat(),
            "summary": {"actioned": len(done), "deleted": count("delete_row", "delete_chunk"), "redacted": count("redact_columns"), "files_redacted": count("redact_file_line"),
                        "retained": count("retain_legal_hold"), "decoys_untouched": len(decoys), "residuals": len(residuals)},
            "items": items, "decoys": decoys, "residuals": residuals,
            "totals": {"cost_usd": run["cost_usd"], "latency_ms": run["latency_ms"]}}
    body = signing.sign(json.loads(json.dumps(body, default=str)))   # sign exactly what the database will return
    with db.pool().connection() as c:
        c.execute("INSERT INTO orkiestro.reports (run_id, body) VALUES (%s,%s) ON CONFLICT (run_id) DO UPDATE SET body = EXCLUDED.body",
                  (run_id, Jsonb(body)))
    return body


def run_view(run_id) -> dict | None:
    with db.pool().connection() as c:
        c.row_factory = psycopg.rows.dict_row
        r = c.execute("""SELECT r.*, q.regime, q.identifiers, q.received_at, q.due_at FROM orkiestro.runs r
                         JOIN orkiestro.requests q ON q.id = r.request_id WHERE r.run_id = %s""", (run_id,)).fetchone()
        if not r:
            return None
        plan = c.execute("SELECT plan_id FROM orkiestro.plans WHERE run_id=%s ORDER BY created_at DESC LIMIT 1", (run_id,)).fetchone()
        plan_out = None
        if plan:
            pid = plan["plan_id"]
            items = c.execute("""SELECT id, hit_id, locator, action, columns, reason, added_by, status FROM orkiestro.plan_items
                                 WHERE plan_id=%s ORDER BY ordering""", (pid,)).fetchall()
            appr = c.execute("SELECT approved_by, approved_at FROM orkiestro.approvals WHERE plan_id=%s", (pid,)).fetchone()
            sha = c.execute("SELECT orkiestro.plan_hash(%s)", (pid,)).fetchone()["plan_hash"]
            plan_out = {"plan_id": pid, "plan_sha256": sha, "approved": bool(appr),
                        "approved_by": appr["approved_by"] if appr else None,
                        "approved_at": appr["approved_at"] if appr else None, "items": items}
        rep = c.execute("SELECT body FROM orkiestro.reports WHERE run_id=%s", (run_id,)).fetchone()
        hits = c.execute("""SELECT id, store, locator, matched_value, path, verdict, confidence, evidence, decided_by, found_by
                            FROM orkiestro.hits WHERE run_id=%s ORDER BY created_at, locator""", (run_id,)).fetchall()
    view = {"run_id": r["run_id"], "request_id": r["request_id"], "status": r["status"], "regime": r["regime"],
            "identifiers": r["identifiers"], "received_at": r["received_at"], "due_at": r["due_at"], "round": r["round"],
            "totals": {"tokens_in": r["tokens_in"], "tokens_out": r["tokens_out"], "cost_usd": round(r["cost_usd"], 6),
                       "latency_ms": r["latency_ms"], "llm_calls": r["llm_calls"], "tool_calls": r["tool_calls"]},
            "hits": hits, "plan": plan_out, "report": rep["body"] if rep else None, "error": r["error"]}
    return json.loads(json.dumps(view, default=str))
