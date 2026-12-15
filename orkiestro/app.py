"""FastAPI app: HTTP API (docs/api.md section 4) and SSE (section 5)."""
import asyncio
import hashlib
import hmac
import json
import logging
import threading
import time
from contextlib import asynccontextmanager

import psycopg.rows
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from . import trace, config, db, pipeline, signing, worker

log = logging.getLogger("orkiestro.app")
WEB = config.ROOT / "web"
FINAL = {"completed", "failed", "budget_exceeded", "rejected"}
_reset_lock = threading.Lock()
_last_reset = 0.0


def seed_demo(force=False) -> bool:
    """Generate seed 0 when sandbox is empty (or force). Returns True when generated."""
    try:
        from sandbox import generate as gen
    except ImportError:
        log.warning("sandbox.generate not importable; skipping seed")
        return False
    if not force:
        try:
            with db.pool().connection() as c:
                exports = config.var_dir() / "exports"
                # export files live on the host's temporary disk: re-seed when a restart lost them
                if c.execute("SELECT count(*) FROM sandbox.customers").fetchone()[0] > 0 and any(exports.glob("*")):
                    return False
        except psycopg.Error:
            pass
    var = config.var_dir()
    gen.generate(0, config.database_url(), str(var / "exports"), str(var / "manifests"),
                 "api" if config.env("OPENROUTER_API_KEY") else "fake")
    db.grant_sandbox()
    return True


SEED = {"state": "ready", "error": None}   # demo data: seeding | ready | failed
RETRY_S = 120


def _seed_background(retry_s=None):
    """Seed in a background thread so the port binds at once. Never raises; one retry after RETRY_S."""
    retry_s = RETRY_S if retry_s is None else retry_s
    for attempt in (1, 2):
        SEED.update(state="seeding", error=None)
        try:
            seed_demo()
            SEED["state"] = "ready"
            return
        except Exception as e:  # noqa: BLE001
            log.exception("demo seed failed (attempt %d)", attempt)
            SEED.update(state="failed", error=f"{type(e).__name__}: {str(e)[:200]}")
            if attempt == 1:
                time.sleep(retry_s)


def _seed_gate():
    if SEED["state"] == "seeding":
        raise HTTPException(503, "demo data is being prepared, try again in a minute")
    if SEED["state"] == "failed":
        raise HTTPException(503, f"demo data failed to prepare: {SEED['error']}")


@asynccontextmanager
async def lifespan(app):
    try:
        await asyncio.to_thread(db.migrate)
    except BaseException:
        db.close_all()
        raise
    if config.demo_mode():
        SEED["state"] = "seeding"
        threading.Thread(target=_seed_background, name="ork-seed", daemon=True).start()
    worker.start()
    yield
    worker.stop()
    db.close_all()


app = FastAPI(lifespan=lifespan)
templates = Jinja2Templates(directory=str(WEB / "templates"))
if (WEB / "static").is_dir():
    app.mount("/static", StaticFiles(directory=str(WEB / "static")), name="static")


@app.exception_handler(HTTPException)
async def _http_err(request, exc):
    return JSONResponse({"error": str(exc.detail)}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def _val_err(request, exc):
    return JSONResponse({"error": "invalid request: " + "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())}, status_code=422)


_RECENT: dict[str, list[float]] = {}   # client address -> times of recent new requests
_RECENT_LOCK = threading.Lock()


def client_address(request: Request) -> str:
    """Rightmost X-Forwarded-For entry: the one added by the hosting proxy (left entries can be forged)."""
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[-1].strip() if fwd else (request.client.host if request.client else "unknown")


def check_rate(addr: str) -> None:
    limit = config.rate_per_hour()
    if limit <= 0:
        return
    now = time.time()
    with _RECENT_LOCK:
        recent = [t for t in _RECENT.get(addr, []) if now - t < 3600]
        if len(recent) >= limit:
            wait = int(3600 - (now - recent[0])) // 60 + 1
            raise HTTPException(429, f"limit of {limit} new requests per hour reached for this visitor; try again in {wait} min")
        _RECENT[addr] = recent + [now]


ALLOWED_IDS = ("email", "full_name", "phone", "customer_id")
DEMO_DOMAINS = ("example.com", "example.org", "example.net")
ACTIVE = ("queued", "discovering", "resolving", "planning", "awaiting_approval", "executing", "proving")


def run_token(run_id) -> str:
    """Capability for approving or rejecting one run: given only to the browser that created it."""
    key = hashlib.sha256(b"orkiestro-approve:" + signing.private_seed()).digest()
    return hmac.new(key, str(run_id).encode(), hashlib.sha256).hexdigest()[:32]


def _require_token(plan_id: str, request: Request) -> None:
    with db.pool().connection() as c:
        try:
            row = c.execute("SELECT run_id FROM orkiestro.plans WHERE plan_id = %s", (plan_id,)).fetchone()
        except psycopg.errors.InvalidTextRepresentation:
            row = None
    if not row:
        raise HTTPException(404, "plan not found")
    if not hmac.compare_digest(request.headers.get("x-run-token", ""), run_token(row[0])):
        raise HTTPException(403, "only the browser that created this request can approve or reject its plan")


def _clean_identifiers(raw: dict) -> dict:
    extra = set(raw) - set(ALLOWED_IDS)
    if extra:
        raise HTTPException(422, f"unknown identifiers {sorted(extra)}; allowed: {list(ALLOWED_IDS)}")
    ids = {k: str(v).strip() for k, v in raw.items() if v not in (None, "")}
    if any(len(v) > 200 for v in ids.values()):
        raise HTTPException(422, "each identifier must be at most 200 characters")
    email = ids.get("email", "")
    if "@" not in email:
        raise HTTPException(422, "identifiers.email is required")
    if config.demo_mode() and email.rsplit("@", 1)[1].lower() not in DEMO_DOMAINS:
        raise HTTPException(422, "the demo holds only fictional people at example.com, example.org or example.net; "
                                 "do not enter real personal data")
    return ids


def _isolate_demo_run() -> None:
    """Public demo: one run at a time, each on a freshly reset sandbox, so every visitor sees the full demo."""
    if not (config.demo_mode() and config.env("ORK_DEMO_ISOLATE", "1") == "1"):
        return
    with db.pool().connection() as c:
        busy = c.execute("SELECT count(*) FROM orkiestro.runs WHERE status = ANY(%s) AND updated_at > now() - interval '10 minutes'",
                         (list(ACTIVE),)).fetchone()[0]
    if busy:
        raise HTTPException(429, "another demo run is in progress; try again in a few minutes")
    with _reset_lock:
        seed_demo(force=True)


class NewRequest(BaseModel):
    identifiers: dict
    regime: str


class Approve(BaseModel):
    approved_by: str


class Reject(BaseModel):
    reason: str = ""


@app.get("/healthz")
def healthz():
    return {"ok": True, "demo_data": SEED["state"]}


@app.get("/")
def index(request: Request):
    return templates.TemplateResponse(request, "index.html", {})


@app.get("/runs/{run_id}")
def run_page(request: Request, run_id: str):
    return templates.TemplateResponse(request, "run.html", {"run_id": run_id})


@app.post("/api/requests", status_code=201)
def post_request(body: NewRequest, request: Request):
    _seed_gate()
    ids = _clean_identifiers(body.identifiers)
    if body.regime not in ("GDPR", "CCPA"):
        raise HTTPException(422, "regime must be GDPR or CCPA")
    if trace.cost_today() >= config.daily_budget():
        raise HTTPException(429, f"daily demo budget of ${config.daily_budget():.2f} reached; try again after 00:00 UTC")
    check_rate(client_address(request))
    _isolate_demo_run()
    rid, run = pipeline.create_request(ids, body.regime)
    return {"request_id": rid, "run_id": run, "token": run_token(run)}


@app.get("/api/public-key")
def public_key():
    return {"alg": "ed25519", "public_key": signing.public_key_b64()}


@app.get("/api/requests")
def list_requests():
    with db.pool().connection() as c:
        c.row_factory = psycopg.rows.dict_row
        rows = c.execute("""SELECT q.id AS request_id, r.run_id, q.identifiers, q.regime, q.received_at, q.due_at, r.status
                            FROM orkiestro.requests q JOIN orkiestro.runs r ON r.request_id = q.id
                            ORDER BY q.received_at DESC LIMIT 100""").fetchall()
    out = [{"request_id": r["request_id"], "run_id": r["run_id"], "subject_label": r["identifiers"].get("full_name") or r["identifiers"].get("email"),
            "regime": r["regime"], "received_at": r["received_at"], "due_at": r["due_at"], "status": r["status"]} for r in rows]
    return json.loads(json.dumps(out, default=str))


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    try:
        v = pipeline.run_view(run_id)
    except psycopg.errors.InvalidTextRepresentation:
        v = None
    if not v:
        raise HTTPException(404, "run not found")
    return v


def _steps(run_id, after):
    with db.pool().connection() as c:
        c.row_factory = psycopg.rows.dict_row
        steps = c.execute("""SELECT seq, agent, kind, summary, input, output, tokens_in, tokens_out, cost_usd, latency_ms, created_at
                             FROM orkiestro.trace_steps WHERE run_id=%s AND seq > %s ORDER BY seq""", (run_id, after)).fetchall()
        st = c.execute("SELECT status, round FROM orkiestro.runs WHERE run_id=%s", (run_id,)).fetchone()
    return steps, st


def _ev(event, data):
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


@app.get("/api/runs/{run_id}/events")
async def events(run_id: str):
    try:
        _, st = await asyncio.to_thread(_steps, run_id, 0)
    except psycopg.errors.InvalidTextRepresentation:
        st = None
    if not st:
        raise HTTPException(404, "run not found")

    async def gen():
        after, last = 0, None
        while True:
            steps, st = await asyncio.to_thread(_steps, run_id, after)
            for s in steps:
                after = s["seq"]
                yield _ev("step", s)
            cur = {"status": st["status"], "round": st["round"]}
            if cur != last:
                last = cur
                yield _ev("status", cur)
            if st["status"] in FINAL and not steps:
                yield _ev("done", {"status": st["status"]})
                return
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.post("/api/plans/{plan_id}/approve")
def approve_plan(plan_id: str, body: Approve, request: Request):
    _require_token(plan_id, request)
    try:
        sha = pipeline.approve(plan_id, body.approved_by)
    except LookupError:
        raise HTTPException(404, "plan not found")
    except pipeline.ApprovalError as e:
        raise HTTPException(409, str(e))
    except psycopg.errors.InvalidTextRepresentation:
        raise HTTPException(404, "plan not found")
    return {"ok": True, "plan_sha256": sha}


@app.post("/api/plans/{plan_id}/reject")
def reject_plan(plan_id: str, body: Reject, request: Request):
    _require_token(plan_id, request)
    try:
        pipeline.reject(plan_id, body.reason)
    except (LookupError, psycopg.errors.InvalidTextRepresentation):
        raise HTTPException(404, "plan not found")
    except pipeline.ApprovalError as e:
        raise HTTPException(409, str(e))
    return {"ok": True}


@app.post("/api/demo/reset")
def demo_reset():
    global _last_reset
    if not config.demo_mode():
        raise HTTPException(404, "demo mode is off")
    _seed_gate()
    with db.pool().connection() as c:
        if c.execute("SELECT count(*) FROM orkiestro.runs WHERE status = ANY(%s) AND updated_at > now() - interval '10 minutes'",
                     (list(ACTIVE),)).fetchone()[0]:
            raise HTTPException(429, "a demo run is in progress; reset is refused until it finishes")
    with _reset_lock:
        if time.time() - _last_reset < 60:
            raise HTTPException(429, "reset is limited to once per 60 s")
        _last_reset = time.time()
        if not seed_demo(force=True):
            raise HTTPException(500, "sandbox.generate is not available")
    return {"ok": True}
