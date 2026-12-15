"""Trace steps and run status/totals."""
import json

from psycopg.types.json import Jsonb

from . import db


def _clip(v, limit=6000):
    s = json.dumps(v, default=str)
    if len(s) <= limit:
        return json.loads(s)
    return {"truncated": s[:limit]}


def step(run_id, agent, kind, summary, input=None, output=None,
         tokens_in=0, tokens_out=0, cost_usd=0.0, latency_ms=0) -> int:
    summary = " ".join(str(summary).split())
    if len(summary) > 160:
        summary = summary[:157] + "..."
    with db.pool().connection() as c:
        seq = c.execute(
            """INSERT INTO orkiestro.trace_steps
               (run_id, seq, agent, kind, summary, input, output, tokens_in, tokens_out, cost_usd, latency_ms)
               SELECT %s, coalesce(max(seq), 0) + 1, %s, %s, %s, %s, %s, %s, %s, %s, %s
               FROM orkiestro.trace_steps WHERE run_id = %s RETURNING seq""",
            (run_id, agent, kind, summary, Jsonb(_clip(input or {})), Jsonb(_clip(output or {})),
             tokens_in, tokens_out, cost_usd, latency_ms, run_id)).fetchone()[0]
        c.execute(
            """UPDATE orkiestro.runs SET tokens_in = tokens_in + %s, tokens_out = tokens_out + %s,
               cost_usd = cost_usd + %s, latency_ms = latency_ms + %s,
               llm_calls = llm_calls + %s, tool_calls = tool_calls + %s, updated_at = now()
               WHERE run_id = %s""",
            (tokens_in, tokens_out, cost_usd, latency_ms, int(kind == "llm"), int(kind == "tool"), run_id))
    return seq


def set_status(run_id, status, round=None, error=None) -> None:
    with db.pool().connection() as c:
        c.execute(
            """UPDATE orkiestro.runs SET status = %s, round = coalesce(%s, round),
               error = coalesce(%s, error), updated_at = now() WHERE run_id = %s""",
            (status, round, error, run_id))
        c.execute("UPDATE orkiestro.requests SET status = %s WHERE id = (SELECT request_id FROM orkiestro.runs WHERE run_id = %s)",
                  (status, run_id))


def run_cost(run_id) -> float:
    with db.pool().connection() as c:
        return c.execute("SELECT cost_usd FROM orkiestro.runs WHERE run_id = %s", (run_id,)).fetchone()[0]


def cost_today() -> float:
    """Total LLM spend recorded since 00:00 UTC across all runs."""
    with db.pool().connection() as c:
        return float(c.execute("SELECT coalesce(sum(cost_usd), 0) FROM orkiestro.trace_steps "
                               "WHERE created_at >= date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'").fetchone()[0])
