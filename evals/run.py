"""Full-pipeline eval: generate each seed into ork_eval, run Orkiestro with real Gemini, auto-approve
as "eval-harness" (every round), score against the manifest.

    python -m evals.run --split dev|test [--seeds 1,2] [--limit N] [--model gemini-2.5-flash-lite]
"""
import argparse
import json
import os
import time
import traceback

from . import common
from .score import actioned_from_report, score

APPROVER = "eval-harness"
TERMINAL = {"completed", "failed", "budget_exceeded", "rejected"}
SEED_TIMEOUT_S = 900
MAX_APPROVALS = 4


def reset_eval_db_jobs(conn):
    """Leftover jobs from an interrupted seed must not be picked up by the next one."""
    conn.execute("UPDATE orkiestro.jobs SET status='failed', locked_at=NULL WHERE status IN ('queued','running')")


def run_one(seed, manifest, pipeline, worker, LLM, db, psycopg_connect):
    """Run the pipeline for one generated seed. Returns the metrics dict (without scoring)."""
    subj = manifest["subject"]
    t0 = time.time()
    request_id, run_id = pipeline.create_request({"email": subj["email"], "full_name": subj["full_name"]}, "GDPR")
    llm = LLM(run_id)
    t_appr = None
    approvals = 0
    view = None
    while time.time() - t0 < SEED_TIMEOUT_S:
        worker.drain(llm)
        view = pipeline.run_view(run_id)
        status = view["status"]
        if status in TERMINAL:
            break
        if status == "awaiting_approval":
            if approvals >= MAX_APPROVALS:
                raise RuntimeError("more than %d approval rounds" % MAX_APPROVALS)
            if t_appr is None:
                t_appr = time.time() - t0
            pipeline.approve(view["plan"]["plan_id"], APPROVER)
            approvals += 1
            continue
        time.sleep(2)   # a job is waiting for a retry delay or an advisory lock
    else:
        raise TimeoutError(f"seed {seed} did not finish within {SEED_TIMEOUT_S}s (status {view and view['status']})")
    wall = time.time() - t0
    with psycopg_connect(common.EVAL_DSN) as c:
        retries = c.execute("SELECT count(*) FROM orkiestro.trace_steps WHERE run_id=%s AND kind='retry'", (run_id,)).fetchone()[0]
        errors = c.execute("SELECT count(*) FROM orkiestro.trace_steps WHERE run_id=%s AND kind='error'", (run_id,)).fetchone()[0]
        report = view["report"]
        if report is None:   # run did not reach a report: score what was actually executed
            done = c.execute("""SELECT pi.locator FROM orkiestro.plan_items pi JOIN orkiestro.plans p USING (plan_id)
                                WHERE p.run_id=%s AND pi.status='done'""", (run_id,)).fetchall()
            actioned = {r[0] for r in done}
            scored_from = "executed plan items (no report)"
        else:
            actioned = actioned_from_report(report)
            scored_from = "report"
    tot = view["totals"]
    return {"run_id": run_id, "final_status": view["status"], "run_error": view["error"], "rounds": view["round"],
            "approvals": approvals, "time_to_approval_s": None if t_appr is None else round(t_appr, 2),
            "wall_s": round(wall, 2), "cost_usd": tot["cost_usd"], "llm_calls": tot["llm_calls"],
            "tool_calls": tot["tool_calls"], "tokens_in": tot["tokens_in"], "tokens_out": tot["tokens_out"],
            "retry_steps": retries, "error_steps": errors, "scored_from": scored_from,
            "hits_by_source": _count_by(view["hits"], "found_by"),
            "_actioned": actioned, "_residuals": (report or {}).get("residuals") if report else None}


def _count_by(items, key):
    out = {}
    for i in items:
        out[i.get(key)] = out.get(i.get(key), 0) + 1
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m evals.run")
    common.add_args(ap)
    ap.add_argument("--model", help="OpenRouter model id (default: ORK_MODEL or google/gemini-3.1-flash-lite)")
    ap.add_argument("--embed", choices=["api", "gemini", "fake"], default="api",
                    help="embeddings for the generated doc_chunks (default api = OpenRouter; fake only for harness smoke tests)")
    a = ap.parse_args(argv)
    seeds = common.resolve_seeds(a)
    common.setup_env()
    if a.model:
        os.environ["ORK_MODEL"] = a.model
    common.ensure_database()
    from sandbox import bitext
    try:
        bitext.ensure_dataset()
    except bitext.BitextError as e:
        raise SystemExit(f"error: {e}")
    from psycopg import connect
    from orkiestro import config, db, pipeline, worker
    from orkiestro.llm import LLM
    model = config.model()
    db.migrate()
    rows = []
    for seed in seeds:
        row = {"seed": seed}
        try:
            with connect(common.EVAL_DSN, autocommit=True) as c:
                reset_eval_db_jobs(c)
            manifest = common.generate_seed(seed, a.embed)
            r = run_one(seed, manifest, pipeline, worker, LLM, db, connect)
            actioned, residuals = r.pop("_actioned"), r.pop("_residuals")
            row.update(r)
            row.update(score(manifest, actioned, residuals if residuals is not None else ([] if r["scored_from"] == "report" else None)))
            row["actioned_total"] = len(actioned)
        except Exception as e:  # noqa: BLE001
            row["final_status"] = row.get("final_status") or "error"
            row["error"] = f"{type(e).__name__}: {e}"[:500]
            row["traceback"] = traceback.format_exc()[-1500:]
            print(f"seed {seed} FAILED: {row['error']}", flush=True)
        rows.append(row)
        print(f"seed {seed}: {row.get('final_status')} planted {row.get('planted_actioned')}/{row.get('planted_total')} "
              f"extra {row.get('extra_actions')} wall {row.get('wall_s')}", flush=True)
    agg = common.aggregate(rows)
    common.print_table(rows, agg, f"orkiestro, model {model}, split {a.split}, seeds {seeds}")
    path = common.write_results(a.split, model, {
        "system": "orkiestro", "model": model, "seeds": seeds, "embed": a.embed, "approver": APPROVER,
        "price_table_usd_per_1m_tokens": config.PRICES, "bitext": common.bitext_info()}, rows, agg)
    print(f"wrote {path}")
    db.close_all()


if __name__ == "__main__":
    main()
