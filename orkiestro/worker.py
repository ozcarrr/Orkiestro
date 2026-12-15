"""Postgres job queue (FOR UPDATE SKIP LOCKED) with a per-subject advisory lock."""
import logging
import threading
import zlib

from . import db, openrouter, pipeline, trace
from .llm import BudgetExceeded

log = logging.getLogger("orkiestro.worker")
MAX_ATTEMPTS = 3
_stop = threading.Event()


def claim():
    with db.pool().connection() as c:
        row = c.execute("""UPDATE orkiestro.jobs SET status='running', locked_at=now(), attempts=attempts+1
                           WHERE id = (SELECT id FROM orkiestro.jobs WHERE status='queued' AND run_after <= now()
                                       ORDER BY created_at FOR UPDATE SKIP LOCKED LIMIT 1)
                           RETURNING id, run_id, kind, attempts, request_id""").fetchone()
    return row


def finish(job_id, status, delay_s=0):
    with db.pool().connection() as c:
        c.execute("UPDATE orkiestro.jobs SET status=%s, locked_at=NULL, run_after=now() + make_interval(secs => %s) WHERE id=%s",
                  (status, delay_s, job_id))


def process(job, llm=None) -> None:
    job_id, run_id, kind, attempts, request_id = job
    with db.pool().connection() as c:
        email = c.execute("SELECT lower(identifiers->>'email') FROM orkiestro.requests WHERE id=%s", (request_id,)).fetchone()[0]
        key = zlib.crc32(email.encode())
        if not c.execute("SELECT pg_try_advisory_lock(%s)", (key,)).fetchone()[0]:
            finish(job_id, "queued", 3)           # same subject is being processed: wait
            with db.pool().connection() as c2:
                c2.execute("UPDATE orkiestro.jobs SET attempts = attempts - 1 WHERE id=%s", (job_id,))
            return
        try:
            pipeline.run_job(run_id, kind, llm)
            finish(job_id, "done")
        except BudgetExceeded as e:
            trace.step(run_id, "system", "error", f"budget exceeded: {e}")
            trace.set_status(run_id, "budget_exceeded", error=str(e))
            finish(job_id, "done")
        except openrouter.APIError as e:
            if e.status not in (401, 402):
                retry_or_fail(job_id, run_id, attempts, e)
            else:  # key limit reached or key missing: retrying cannot help
                msg = ("the demo's model budget is used up (API key limit reached); the run cannot continue"
                       if e.status == 402 else "the model API key is missing or invalid")
                trace.step(run_id, "system", "error", msg)
                trace.set_status(run_id, "budget_exceeded" if e.status == 402 else "failed", error=msg)
                finish(job_id, "done")
        except Exception as e:  # noqa: BLE001
            retry_or_fail(job_id, run_id, attempts, e)
        finally:
            c.execute("SELECT pg_advisory_unlock(%s)", (key,))


def retry_or_fail(job_id, run_id, attempts, e) -> None:
    """Requeue a failed job with backoff, or mark the run failed after MAX_ATTEMPTS."""
    log.exception("job %s failed", job_id)
    trace.step(run_id, "system", "error", f"job attempt {attempts} failed: {type(e).__name__}: {str(e)[:100]}")
    if attempts >= MAX_ATTEMPTS:
        trace.set_status(run_id, "failed", error=f"{type(e).__name__}: {e}"[:500])
        finish(job_id, "failed")
    else:
        finish(job_id, "queued", 5 * attempts)


def drain(llm=None, limit=50) -> int:
    """Process queued jobs in the calling thread (used by tests)."""
    n = 0
    while n < limit and (job := claim()):
        process(job, llm)
        n += 1
    return n


def loop(poll_s=1.0) -> None:
    with db.pool().connection() as c:   # crash recovery: a job left running by a dead process goes back to the queue
        c.execute("UPDATE orkiestro.jobs SET status='queued', locked_at=NULL WHERE status='running'")
    while not _stop.is_set():
        try:
            job = claim()
        except Exception:  # noqa: BLE001
            log.exception("claim failed")
            _stop.wait(5)
            continue
        if job:
            process(job)
        else:
            _stop.wait(poll_s)


def start() -> threading.Thread:
    _stop.clear()
    t = threading.Thread(target=loop, name="ork-worker", daemon=True)
    t.start()
    return t


def stop() -> None:
    _stop.set()
