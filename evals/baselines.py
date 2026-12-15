"""Two deterministic baselines, scored exactly like Orkiestro (evals.score). No LLM.

  grep  case-insensitive exact search for the subject's email and full name across every text column
        of every sandbox table and both export files; every matching row or line is "actioned".
  fk    the customers row with exactly the subject's email, then orders, order_items and invoices by
        foreign key. Nothing else.

Seeds are generated with --embed fake: embeddings only fill doc_chunks.embedding, which neither
baseline reads, so fake and real embeddings give the same baseline results.

    python -m evals.baselines --split dev|test [--seeds 1,2] [--limit N]
"""
import argparse
import time
from pathlib import Path

from . import common
from .score import score

FILES = ["marketing_export.csv", "app.log"]


def grep_baseline(conn, exports_dir, manifest_subject):
    needles = [manifest_subject["email"].lower(), manifest_subject["full_name"].lower()]
    out = set()
    tables = [r[0] for r in conn.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema='sandbox' AND table_type='BASE TABLE'")]
    for t in sorted(tables):
        cols = [r[0] for r in conn.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='sandbox' AND table_name=%s "
            "AND data_type IN ('text','character varying','character') ORDER BY ordinal_position", (t,))]
        if not cols or not conn.execute(
                "SELECT 1 FROM information_schema.columns WHERE table_schema='sandbox' AND table_name=%s AND column_name='id'",
                (t,)).fetchone():
            continue
        sel = ", ".join(f'"{c}"' for c in cols)
        for row in conn.execute(f'SELECT id, {sel} FROM sandbox."{t}"'):
            blob = " ".join(str(v) for v in row[1:] if v is not None).lower()
            if any(n in blob for n in needles):
                out.add(f"pg:sandbox.{t}:{row[0]}")
    for name in FILES:
        for n, line in enumerate((Path(exports_dir) / name).read_text().split("\n"), 1):
            if any(x in line.lower() for x in needles):
                out.add(f"file:{name}:{n}")
    return out


def fk_baseline(conn, email):
    out = set()
    cust = [r[0] for r in conn.execute("SELECT id FROM sandbox.customers WHERE email = %s", (email,))]
    out |= {f"pg:sandbox.customers:{i}" for i in cust}
    orders = [r[0] for r in conn.execute("SELECT id FROM sandbox.orders WHERE customer_id = ANY(%s)", (cust,))]
    out |= {f"pg:sandbox.orders:{i}" for i in orders}
    out |= {f"pg:sandbox.order_items:{r[0]}" for r in conn.execute(
        "SELECT id FROM sandbox.order_items WHERE order_id = ANY(%s)", (orders,))}
    out |= {f"pg:sandbox.invoices:{r[0]}" for r in conn.execute(
        "SELECT id FROM sandbox.invoices WHERE order_id = ANY(%s)", (orders,))}
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m evals.baselines")
    common.add_args(ap)
    a = ap.parse_args(argv)
    seeds = common.resolve_seeds(a)
    common.setup_env()
    common.ensure_database()
    import psycopg
    from sandbox import bitext
    try:
        bitext.ensure_dataset()
    except bitext.BitextError as e:
        raise SystemExit(f"error: {e}")
    rows = {"grep": [], "fk": []}
    for seed in seeds:
        try:
            m = common.generate_seed(seed, "fake")
        except Exception as e:  # noqa: BLE001
            for k in rows:
                rows[k].append({"seed": seed, "final_status": "error", "error": f"generate: {type(e).__name__}: {e}"})
            continue
        with psycopg.connect(common.EVAL_DSN, autocommit=True) as conn:
            for name, fn in (("grep", lambda: grep_baseline(conn, common.EVAL_VAR / "exports", m["subject"])),
                             ("fk", lambda: fk_baseline(conn, m["subject"]["email"]))):
                t0 = time.time()
                try:
                    actioned = fn()
                    row = {"seed": seed, "final_status": "completed", **score(m, actioned),
                           "wall_s": round(time.time() - t0, 3), "actioned_total": len(actioned)}
                except Exception as e:  # noqa: BLE001
                    row = {"seed": seed, "final_status": "error", "error": f"{type(e).__name__}: {e}"}
                rows[name].append(row)
    info = common.bitext_info()
    for name, rs in rows.items():
        agg = common.aggregate(rs)
        common.print_table(rs, agg, f"baseline {name}, split {a.split}, seeds {seeds}")
        path = common.write_results(a.split, f"baseline-{name}", {
            "system": f"baseline-{name}", "model": None, "seeds": seeds, "embed": "fake", "bitext": info}, rs, agg)
        print(f"wrote {path}")


if __name__ == "__main__":
    main()
