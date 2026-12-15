"""Mock backend for UI development. Run: .venv/bin/uvicorn web.dev_mock:app --port 8001"""
import asyncio
import hashlib
import json
import base64
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

HERE = Path(__file__).parent
app = FastAPI()
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=str(HERE / "templates"))
DELAY = 0.7  # seconds between fixture steps; tests set it to 0

NOW = datetime.now(timezone.utc).replace(microsecond=0)
iso = lambda d: d.isoformat().replace("+00:00", "Z")


KEY = Ed25519PrivateKey.generate()
PUBKEY_B64 = base64.b64encode(KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


def sign_report(report):
    canon = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    return dict(report, signature={"alg": "ed25519", "public_key": PUBKEY_B64,
                                   "signed_sha256": hashlib.sha256(canon).hexdigest(),
                                   "signature": base64.b64encode(KEY.sign(canon)).decode()})


def H(n, locator, value, path, verdict, conf, evidence, by, found=None):
    store = "files" if locator.startswith("file:") else "postgres"
    return {"id": f"hit-{n}", "store": store, "locator": locator, "matched_value": value, "path": path,
            "verdict": verdict, "confidence": conf, "evidence": evidence, "decided_by": by,
            "found_by": found or ("llm" if by == "llm" else "rules")}


HITS = [
    H(1, "pg:sandbox.customers:17", "jane.doe@example.com", "direct", "match", 1.0, ["exact email match", "same phone"], "rules"),
    H(2, "pg:sandbox.orders:204", "jane.doe@example.com", "join:orders.customer_id", "match", 0.99, ["customer_id = 17"], "rules"),
    H(3, "pg:sandbox.invoices:9", "Jane Doe", "join:invoices.order_id", "match", 0.98, ["order 204 belongs to customer 17", "invoice under statutory retention"], "rules"),
    H(4, "pg:sandbox.analytics_events:301", "sha256(jane.doe@example.com)", "sha256(email)", "match", 0.96, ["hash equals sha256 of subject email"], "rules"),
    H(5, "pg:sandbox.support_tickets:44", "ORD-10421", "order_number ORD-10421", "match", 0.9, ["ticket body cites order ORD-10421 owned by subject", "writer signs as Jane"], "llm"),
    H(6, "pg:sandbox.doc_chunks:88", "ticket 44 excerpt", "lineage:source_ticket_id", "match", 0.95, ["source_ticket_id = 44"], "rules"),
    H(7, "pg:sandbox.doc_chunks:91", "refund thread summary", "semantic:0.83", "uncertain", 0.62, ["semantic neighbour of chunk 88", "no identifier present"], "llm"),
    H(8, "pg:sandbox.customers:18", "jane.doe@other.org", "direct", "decoy", 0.93, ["same name, different email", "different phone and address"], "llm"),
    H(9, "pg:sandbox.customers:19", "janet.doe@example.com", "direct", "decoy", 0.97, ["name is Janet D\u00f6e, not Jane", "different email"], "llm"),
    H(10, "file:app.log:40", "jane.doe@example.com", "direct", "match", 1.0, ["exact email in log line"], "rules"),
    H(11, "file:marketing_export.csv:213", "jane.doe@example.com", "direct", "match", 1.0, ["exact email in csv row"], "rules"),
    H(12, "file:app.log:77", "Jane D. (order ORD-10421)", "order_number ORD-10421", "match", 0.88, ["log line cites subject's order"], "llm"),
]
HITS[6]["verdict"] = "match"  # resolver settles the uncertain hit later; shown uncertain until then
HITS[6].update(confidence=0.81, evidence=["semantic neighbour of chunk 88", "text quotes subject's refund request"])

PLAN_ITEMS = [
    ("delete_row", "pg:sandbox.customers:17", [], "primary record", "rule"),
    ("delete_row", "pg:sandbox.orders:204", [], "order of subject", "rule"),
    ("retain_legal_hold", "pg:sandbox.invoices:9", [], "invoice must be retained 7 years (tax law)", "rule"),
    ("delete_row", "pg:sandbox.analytics_events:301", [], "hashed identifier is still personal data", "rule"),
    ("redact_columns", "pg:sandbox.support_tickets:44", ["body", "contact_email"], "ticket has other content worth keeping", "llm"),
    ("delete_chunk", "pg:sandbox.doc_chunks:88", [], "derived embedding chunk of ticket 44", "rule"),
    ("delete_chunk", "pg:sandbox.doc_chunks:91", [], "semantic copy of refund thread", "llm"),
    ("redact_file_line", "file:app.log:40", [], "log line contains subject email", "rule"),
    ("redact_file_line", "file:marketing_export.csv:213", [], "export row of subject", "rule"),
    ("redact_file_line", "file:app.log:77", [], "log line cites subject's order", "llm"),
]


def S(agent, kind, summary, inp=None, out=None, ti=0, to=0, cost=0.0, lat=0):
    return dict(agent=agent, kind=kind, summary=summary, input=inp or {}, output=out or {},
                tokens_in=ti, tokens_out=to, cost_usd=cost, latency_ms=lat)


# (status, step). A step with status "gate" waits for approval before it is emitted.
SCRIPT = [
    ("discovering", S("system", "decision", "Run started for jane.doe@example.com (GDPR)")),
    ("discovering", S("discovery", "tool", "list_schema -> 9 tables, 41 columns", {"tool": "list_schema"}, {"tables": 9}, lat=40)),
    ("discovering", S("discovery", "llm", "Choose probes: email, phone, name across text columns", {"prompt": "schema + identifiers"}, {"probes": ["email", "phone", "name"]}, 1450, 210, 0.0006, 820)),
    ("discovering", S("discovery", "tool", "run_select on sandbox.customers -> 3 rows", {"sql": "SELECT id FROM sandbox.customers WHERE email ILIKE $1"}, {"rows": 3}, lat=22)),
    ("discovering", S("discovery", "tool", "run_select on sandbox.analytics_events -> 1 row (sha256 of email)", {"sql": "WHERE user_hash = sha256($1)"}, {"rows": 1}, lat=31)),
    ("discovering", S("discovery", "error", "run_select on sandbox.orders failed: syntax error near 'FORM'", {"sql": "SELECT * FORM sandbox.orders"}, {"error": "syntax error"}, lat=8)),
    ("discovering", S("discovery", "retry", "Retrying query with corrected SQL (attempt 2/3)", {"attempt": 2}, {})),
    ("discovering", S("discovery", "tool", "run_select on sandbox.orders -> 1 row", {"sql": "SELECT id FROM sandbox.orders WHERE customer_id = 17"}, {"rows": 1}, lat=19)),
    ("discovering", S("discovery", "tool", "run_select on sandbox.support_tickets -> 1 row (order number ORD-10421)", {"order": "ORD-10421"}, {"rows": 1}, lat=27)),
    ("discovering", S("discovery", "tool", "semantic_search doc_chunks -> 2 candidates", {"query": "ticket 44 text"}, {"candidates": 2}, lat=240)),
    ("resolving", S("resolver", "decision", "9 candidates: 6 decided by rules, 3 need review", {}, {"rules": 6, "llm": 3})),
    ("resolving", S("resolver", "llm", "Classify 3 candidates (customers 18, 19, chunk 91)", {"candidates": 3}, {"match": 1, "decoy": 2}, 2100, 380, 0.0009, 1100)),
    ("resolving", S("resolver", "decision", "customers:18 Jane Doe other email -> decoy; customers:19 Janet Doe -> decoy", {}, {"decoys": 2})),
    ("planning", S("planner", "llm", "Draft deletion plan from 7 matches", {"matches": 7}, {"items": 7}, 1800, 620, 0.0011, 1500)),
    ("planning", S("planner", "decision", "invoices:9 under legal hold: retain instead of delete", {}, {"action": "retain_legal_hold"})),
    ("planning", S("executor", "guardrail", "write blocked: plan not approved", {"sql": "DELETE FROM sandbox.customers WHERE id = 17"}, {"blocked": True, "reason": "plan not approved"})),
    ("planning", S("critic", "guardrail", "veto: plan item deletes decoy customers:18 (different person)", {"locator": "pg:sandbox.customers:18"}, {"vetoed": True})),
    ("awaiting_approval", S("system", "decision", "Plan ready; waiting for human approval")),
    ("gate", S("system", "decision", "Plan approved; executing")),
    ("executing", S("executor", "tool", "delete_row pg:sandbox.customers:17 -> 1 row", {"locator": "pg:sandbox.customers:17"}, {"rows": 1}, lat=14)),
    ("executing", S("executor", "tool", "delete_row pg:sandbox.orders:204 -> 1 row", {}, {"rows": 1}, lat=12)),
    ("executing", S("executor", "tool", "retain_legal_hold pg:sandbox.invoices:9 (no change)", {}, {"rows": 0}, lat=3)),
    ("executing", S("executor", "tool", "delete_row pg:sandbox.analytics_events:301 -> 1 row", {}, {"rows": 1}, lat=11)),
    ("executing", S("executor", "tool", "redact_columns pg:sandbox.support_tickets:44 [body, contact_email]", {}, {"rows": 1}, lat=16)),
    ("executing", S("executor", "tool", "delete_chunk pg:sandbox.doc_chunks:88, 91 -> 2 rows", {}, {"rows": 2}, lat=18)),
    ("executing", S("executor", "tool", "redact_file_line app.log:40, app.log:77, marketing_export.csv:213", {}, {"lines": 3}, lat=9)),
    ("proving", S("prover", "tool", "Re-scan all stores for email, phone, hash, order number", {}, {"scanned": 9}, lat=310)),
    ("proving", S("prover", "decision", "0 residual copies found on re-scan", {}, {"residuals": 0})),
    ("completed", S("system", "decision", "Run completed")),
]
TOTALS_IN_SCRIPT = ("llm", "tool")


class Run:
    def __init__(self, run_id, identifiers, regime, instant=False, received=None):
        self.id = run_id
        self.identifiers = identifiers
        self.regime = regime
        self.received = received or NOW
        self.emitted = []  # list of (status, step)
        self.status = "queued"
        self.approved_by = None
        self.rejected = None
        self.plan_id = f"plan-{run_id[:8]}"
        self.gate = asyncio.Event()
        self.task = None
        if instant:
            self.approved_by = "dpo@example.com"
            for st, step in SCRIPT:
                self.push(st, step)

    def push(self, st, step):
        if st == "gate":
            st = "executing"
        self.status = st
        self.emitted.append((st, dict(step, seq=len(self.emitted) + 1, created_at=iso(datetime.now(timezone.utc)))))

    async def play(self):
        for st, step in SCRIPT:
            if st == "gate":
                await self.gate.wait()
                if self.rejected is not None:
                    self.status = "rejected"
                    return
            await asyncio.sleep(DELAY)
            self.push(st, step)

    def start(self):
        if self.task is None and not self.status == "completed":
            self.task = asyncio.get_running_loop().create_task(self.play())

    def sha(self):
        return hashlib.sha256(json.dumps(PLAN_ITEMS).encode()).hexdigest()

    def view(self):
        steps = [s for _, s in self.emitted]
        order = ["discovering", "resolving", "planning", "awaiting_approval", "executing", "proving", "completed"]
        rank = order.index(self.status) if self.status in order else -1
        approved = self.approved_by is not None
        done = self.status == "completed"
        hits = [] if rank < 0 else [h for h in HITS if rank >= 1 or h["id"] in ("hit-1", "hit-2", "hit-4")]
        if rank == 1:
            hits = [dict(h, verdict="uncertain", confidence=0.6) if h["id"] in ("hit-8", "hit-9", "hit-7") else h for h in hits]
        plan = None
        if rank >= 3 or self.status == "rejected":
            plan = {"plan_id": self.plan_id, "plan_sha256": self.sha(), "approved": approved,
                    "approved_by": self.approved_by, "approved_at": iso(NOW) if approved else None,
                    "items": [{"id": f"item-{i}", "hit_id": f"hit-{i}", "locator": loc, "action": act, "columns": cols,
                               "reason": why, "added_by": by,
                               "status": ("done" if (done or (rank >= 5)) else "planned")}
                              for i, (act, loc, cols, why, by) in enumerate(PLAN_ITEMS, 1)]}
        report = None
        if done:
            report = sign_report({"run_id": self.id, "completed_at": iso(NOW + timedelta(seconds=14)),
                      "summary": {"actioned": 10, "deleted": 5, "redacted": 4, "retained": 1, "decoys_untouched": 2, "residuals": 0},
                      "items": [{"locator": loc, "action": act, "status": "done", "reason": why} for act, loc, _, why, _ in PLAN_ITEMS],
                      "decoys": [{"locator": h["locator"], "evidence": h["evidence"]} for h in HITS if h["verdict"] == "decoy"],
                      "residuals": [], "totals": {"cost_usd": 0.013281, "latency_ms": 14200, "floor_usd": 1e-05, "zero": 0.0}})
        t = {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "latency_ms": 0, "llm_calls": 0, "tool_calls": 0}
        for s in steps:
            t["tokens_in"] += s["tokens_in"]; t["tokens_out"] += s["tokens_out"]
            t["cost_usd"] += s["cost_usd"]; t["latency_ms"] += s["latency_ms"]
            t["llm_calls"] += s["kind"] == "llm"; t["tool_calls"] += s["kind"] == "tool"
        t["cost_usd"] = round(t["cost_usd"], 6)
        return {"run_id": self.id, "request_id": "req-" + self.id[:8], "status": self.status, "regime": self.regime,
                "identifiers": self.identifiers, "received_at": iso(self.received), "due_at": iso(self.received + timedelta(days=30)),
                "round": 1, "totals": t, "hits": hits, "plan": plan, "report": report,
                "error": ("plan rejected: " + self.rejected) if self.rejected else None}


RUNS = {}
SEED_ID = "00000000-0000-4000-8000-000000000001"


def seed():
    RUNS.clear()
    RUNS[SEED_ID] = Run(SEED_ID, {"email": "jane.doe@example.com", "full_name": "Jane Doe"}, "GDPR",
                        instant=True, received=NOW - timedelta(days=12))


seed()


def err(msg, code=400):
    return JSONResponse({"error": msg}, status_code=code)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/api/public-key")
def public_key():
    return {"alg": "ed25519", "public_key": PUBKEY_B64}


@app.get("/")
def index(request: Request):
    return templates.TemplateResponse(request, "index.html", {})


@app.get("/runs/{run_id}")
def run_page(request: Request, run_id: str):
    return templates.TemplateResponse(request, "run.html", {"run_id": run_id})


@app.post("/api/requests", status_code=201)
async def create_request(request: Request):
    body = await request.json()
    ids = body.get("identifiers") or {}
    if not ids.get("email") or body.get("regime") not in ("GDPR", "CCPA"):
        return err("email and regime (GDPR|CCPA) are required")
    rid = str(uuid.uuid4())
    run = RUNS[rid] = Run(rid, ids, body["regime"])
    run.start()
    return {"request_id": "req-" + rid[:8], "run_id": rid, "token": "mock-token"}


@app.get("/api/requests")
def list_requests():
    rows = []
    for r in sorted(RUNS.values(), key=lambda r: r.received, reverse=True):
        v = r.view()
        rows.append({"request_id": v["request_id"], "run_id": r.id,
                     "subject_label": r.identifiers.get("full_name") or r.identifiers["email"],
                     "regime": r.regime, "received_at": v["received_at"], "due_at": v["due_at"], "status": r.status})
    return rows


@app.get("/api/runs/{run_id}")
def get_run(run_id: str):
    r = RUNS.get(run_id)
    if r is None:
        return err("run not found", 404)
    r.start()
    return r.view()


@app.get("/api/runs/{run_id}/events")
async def events(run_id: str):
    r = RUNS.get(run_id)
    if r is None:
        return err("run not found", 404)
    r.start()

    async def gen():
        sent, last = 0, None
        while True:
            while sent < len(r.emitted):
                st, step = r.emitted[sent]
                sent += 1
                if st != last:
                    last = st
                    yield f"event: status\ndata: {json.dumps({'status': st, 'round': 1})}\n\n"
                yield f"event: step\ndata: {json.dumps(step)}\n\n"
            if r.status in ("completed", "rejected"):
                yield f"event: status\ndata: {json.dumps({'status': r.status, 'round': 1})}\n\n"
                yield f"event: done\ndata: {json.dumps({'status': r.status})}\n\n"
                return
            await asyncio.sleep(0.1)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


def find_plan(plan_id):
    return next((r for r in RUNS.values() if r.plan_id == plan_id), None)


@app.post("/api/plans/{plan_id}/approve")
async def approve(plan_id: str, request: Request):
    r = find_plan(plan_id)
    body = await request.json()
    if r is None:
        return err("plan not found", 404)
    if r.status != "awaiting_approval":
        return err("run is not awaiting_approval", 409)
    if not body.get("approved_by"):
        return err("approved_by is required")
    r.approved_by = body["approved_by"]
    r.gate.set()
    return {"ok": True, "plan_sha256": r.sha()}


@app.post("/api/plans/{plan_id}/reject")
async def reject(plan_id: str, request: Request):
    r = find_plan(plan_id)
    body = await request.json()
    if r is None:
        return err("plan not found", 404)
    if r.status != "awaiting_approval":
        return err("run is not awaiting_approval", 409)
    r.rejected = body.get("reason") or "rejected"
    r.gate.set()
    return {"ok": True}


@app.post("/api/demo/reset")
def reset():
    seed()
    return {"ok": True}
