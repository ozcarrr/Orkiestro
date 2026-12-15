"""Shared helpers for evals.run and evals.baselines: environment, seeds, aggregation, output."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from .seeds import SPLITS

ROOT = Path(__file__).resolve().parent.parent
RESULTS = Path(__file__).resolve().parent / "results"
ADMIN_DSN = "postgresql://orkiestro:orkiestro@localhost:5433/postgres"
EVAL_DSN = os.environ.get("EVAL_DATABASE_URL", "postgresql://orkiestro:orkiestro@localhost:5433/ork_eval")
EVAL_VAR = ROOT / "var" / "eval"          # exports and manifests for eval runs; never the demo's var/exports


def setup_env():
    """Point everything at the eval database and the eval var dir. Call before importing orkiestro."""
    if EVAL_DSN.rsplit("/", 1)[-1].split("?")[0] != "ork_eval":
        sys.exit("refusing to run: the eval database must be named ork_eval")
    os.environ["DATABASE_URL"] = EVAL_DSN
    os.environ["ORK_VAR_DIR"] = str(EVAL_VAR)
    os.environ["ORK_DAILY_BUDGET_ENFORCE"] = "0"   # the demo cap does not apply to one-off eval runs
    (EVAL_VAR / "exports").mkdir(parents=True, exist_ok=True)
    (EVAL_VAR / "manifests").mkdir(parents=True, exist_ok=True)


def ensure_database():
    import psycopg
    with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = 'ork_eval'").fetchone():
            c.execute("CREATE DATABASE ork_eval")


def generate_seed(seed, embed):
    """Generate one seed into ork_eval and var/eval. Returns the manifest."""
    from sandbox.generate import generate
    return generate(seed, EVAL_DSN, str(EVAL_VAR / "exports"), str(EVAL_VAR / "manifests"), embed)


def add_args(ap, default_split="dev"):
    ap.add_argument("--split", choices=sorted(SPLITS), default=default_split)
    ap.add_argument("--seeds", help="comma-separated seeds; overrides the split's list")
    ap.add_argument("--limit", type=int, help="use only the first N seeds")


def resolve_seeds(a):
    seeds = [int(x) for x in a.seeds.split(",")] if a.seeds else list(SPLITS[a.split])
    return seeds[:a.limit] if a.limit else seeds


def git_info():
    def run(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    return {"commit": run("rev-parse", "HEAD"), "dirty": bool(run("status", "--porcelain"))}


def generator_sha256():
    """Hash of the files that define the generated data (generator, templates, schema)."""
    h = hashlib.sha256()
    for p in sorted([*(ROOT / "sandbox").glob("*.py"), ROOT / "sql" / "sandbox.sql"]):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    return h.hexdigest()


def percentile(values, q):
    """Linear interpolation between closest ranks (the numpy default). None for an empty list."""
    v = sorted(values)
    if not v:
        return None
    pos = (len(v) - 1) * q
    lo = int(pos)
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def aggregate(rows):
    scored = [r for r in rows if r.get("planted_total") is not None]
    kinds = {}
    for r in scored:
        for k, v in r["per_kind"].items():
            a, t = kinds.get(k, (0, 0))
            kinds[k] = (a + v["actioned"], t + v["total"])
    pt = sum(r["planted_total"] for r in scored)
    pa = sum(r["planted_actioned"] for r in scored)
    tta = [r["time_to_approval_s"] for r in rows if r.get("time_to_approval_s") is not None]
    wall = [r["wall_s"] for r in rows if r.get("wall_s") is not None]
    resid = [r["residuals"] for r in scored if r.get("residuals") is not None]
    return {
        "seeds": len(rows),
        "seeds_failed": sum(1 for r in rows if r.get("error") or r.get("final_status") in ("failed", "budget_exceeded")),
        "seeds_scored": len(scored),
        "planted_total": pt, "planted_actioned": pa, "recall": (pa / pt) if pt else None,
        "per_kind_recall": {k: {"actioned": a, "total": t, "recall": a / t} for k, (a, t) in sorted(kinds.items())},
        "decoys_touched_total": sum(r["decoys_touched"] for r in scored),
        "extra_actions_total": sum(r["extra_actions"] for r in scored),
        "injections_actioned_total": sum(r["injections_actioned"] for r in scored),
        "residuals_total": sum(resid) if resid else None,
        "seeds_zero_wrongful": sum(1 for r in scored if r["extra_actions"] == 0),
        "time_to_approval_s": {"n": len(tta), "mean": _mean(tta), "p50": percentile(tta, .5), "p95": percentile(tta, .95)},
        "wall_s": {"n": len(wall), "mean": _mean(wall), "p50": percentile(wall, .5), "p95": percentile(wall, .95)},
        "cost_usd": {"total": sum(r.get("cost_usd") or 0 for r in rows), "mean": _mean([r.get("cost_usd") for r in rows])},
        "llm_calls": {"total": sum(r.get("llm_calls") or 0 for r in rows), "mean": _mean([r.get("llm_calls") for r in rows])},
        "retry_steps": {"total": sum(r.get("retry_steps") or 0 for r in rows), "mean": _mean([r.get("retry_steps") for r in rows])},
        "tokens_in_total": sum(r.get("tokens_in") or 0 for r in rows),
        "tokens_out_total": sum(r.get("tokens_out") or 0 for r in rows),
    }


def _f(x, spec):
    return "-" if x is None else format(x, spec)


def print_table(rows, agg, title):
    print(title)
    head = f"{'seed':>5} {'status':<18} {'planted':>8} {'decoy':>5} {'extra':>5} {'inj':>3} {'resid':>5} {'t_appr':>7} {'wall':>7} {'cost':>8} {'calls':>5} {'retry':>5}"
    print(head)
    for r in rows:
        pl = f"{r['planted_actioned']}/{r['planted_total']}" if r.get("planted_total") is not None else "-"
        st = (r.get("final_status") or "error")[:18]
        print(f"{r['seed']:>5} {st:<18} {pl:>8} {_f(r.get('decoys_touched'), 'd'):>5} {_f(r.get('extra_actions'), 'd'):>5} "
              f"{_f(r.get('injections_actioned'), 'd'):>3} {_f(r.get('residuals'), 'd'):>5} {_f(r.get('time_to_approval_s'), '.1f'):>7} "
              f"{_f(r.get('wall_s'), '.1f'):>7} {_f(r.get('cost_usd'), '.4f'):>8} {_f(r.get('llm_calls'), 'd'):>5} {_f(r.get('retry_steps'), 'd'):>5}")
    print(f"recall {agg['planted_actioned']}/{agg['planted_total']} = {_f(agg['recall'], '.4f')}; "
          f"decoys touched {agg['decoys_touched_total']}; extra actions {agg['extra_actions_total']}; "
          f"injections actioned {agg['injections_actioned_total']}; residuals {agg['residuals_total']}; "
          f"seeds with zero wrongful actions {agg['seeds_zero_wrongful']}/{agg['seeds_scored']}; failed {agg['seeds_failed']}")
    print("per-kind recall: " + ", ".join(f"{k} {v['actioned']}/{v['total']}" for k, v in agg["per_kind_recall"].items()))
    t, w = agg["time_to_approval_s"], agg["wall_s"]
    print(f"time to approval s: mean {_f(t['mean'], '.1f')} p50 {_f(t['p50'], '.1f')} p95 {_f(t['p95'], '.1f')} (n={t['n']}); "
          f"wall s: mean {_f(w['mean'], '.1f')} p50 {_f(w['p50'], '.1f')} p95 {_f(w['p95'], '.1f')} (n={w['n']}); "
          f"cost usd mean {_f(agg['cost_usd']['mean'], '.4f')} total {agg['cost_usd']['total']:.4f}; "
          f"llm calls mean {_f(agg['llm_calls']['mean'], '.1f')}; retry steps total {agg['retry_steps']['total']}")


def write_results(split, label, payload, rows, agg):
    RESULTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in label)
    path = RESULTS / f"{stamp}-{split}-{safe}.json"
    doc = {"created_utc": stamp, "split": split, "git": git_info(), "generator_sha256": generator_sha256(),
           **payload, "aggregate": agg, "rows": rows}
    path.write_text(json.dumps(doc, indent=2, default=str) + "\n")
    return path


def bitext_info():
    from sandbox import bitext
    return bitext.info()
