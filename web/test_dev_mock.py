import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient  # noqa: E402

from web import dev_mock  # noqa: E402

HERE = Path(__file__).parent
client = TestClient(dev_mock.app).__enter__()  # one event loop across requests
dev_mock.DELAY = 0
RUN_KEYS = {"run_id", "request_id", "status", "regime", "identifiers", "received_at", "due_at", "round", "totals", "hits", "plan", "report", "error"}
STEP_KEYS = {"seq", "agent", "kind", "summary", "input", "output", "tokens_in", "tokens_out", "cost_usd", "latency_ms", "created_at"}


def test_pages_render():
    assert "new-form" in client.get("/").text
    r = client.get("/runs/abc-123")
    assert r.status_code == 200 and 'data-run-id="abc-123"' in r.text
    assert client.get("/static/app.js").status_code == 200


def test_completed_run_shapes():
    run = client.get(f"/api/runs/{dev_mock.SEED_ID}").json()
    assert set(run) == RUN_KEYS and run["status"] == "completed"
    assert set(run["hits"][0]) == {"id", "store", "locator", "matched_value", "path", "verdict", "confidence", "evidence", "decided_by", "found_by"}
    assert set(run["plan"]) == {"plan_id", "plan_sha256", "approved", "approved_by", "approved_at", "items"}
    assert set(run["plan"]["items"][0]) == {"id", "hit_id", "locator", "action", "columns", "reason", "added_by", "status"}
    assert set(run["report"]) == {"run_id", "completed_at", "summary", "items", "decoys", "residuals", "totals", "signature"}
    assert run["report"]["summary"]["residuals"] == 0
    assert set(client.get("/api/requests").json()[0]) == {"request_id", "run_id", "subject_label", "regime", "received_at", "due_at", "status"}


def test_flow_with_approval_and_sse():
    r = client.post("/api/requests", json={"identifiers": {"email": "a@b.co"}, "regime": "CCPA"})
    assert r.status_code == 201
    run_id = r.json()["run_id"]
    assert client.post("/api/requests", json={"identifiers": {}, "regime": "GDPR"}).status_code == 400
    run = dev_mock.RUNS[run_id]
    import time
    for _ in range(100):
        if run.status == "awaiting_approval":
            break
        time.sleep(0.05)
    assert client.get(f"/api/runs/{run_id}").json()["status"] == "awaiting_approval"
    plan_id = client.get(f"/api/runs/{run_id}").json()["plan"]["plan_id"]
    ok = client.post(f"/api/plans/{plan_id}/approve", json={"approved_by": "dpo"})
    assert ok.json()["ok"] is True and len(ok.json()["plan_sha256"]) == 64
    assert client.post(f"/api/plans/{plan_id}/approve", json={"approved_by": "dpo"}).status_code in (200, 409)
    body = client.get(f"/api/runs/{run_id}/events").text
    assert "event: done" in body and "event: status" in body
    kinds = set()
    import json
    for m in re.finditer(r"event: step\ndata: (.*)\n", body):
        s = json.loads(m.group(1))
        assert set(s) == STEP_KEYS and len(s["summary"]) <= 160
        kinds.add(s["kind"])
    assert kinds == {"llm", "tool", "decision", "error", "retry", "guardrail"}


def test_no_innerhtml_with_data():
    for f in list((HERE / "templates").glob("*.html")) + list((HERE / "static").glob("*.js")):
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write", f.read_text()), f.name


def test_signature_valid_and_public_key():
    import base64, json
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    rep = client.get(f"/api/runs/{dev_mock.SEED_ID}").json()["report"]
    sig = rep.pop("signature")
    canon = json.dumps(rep, sort_keys=True, separators=(",", ":")).encode()
    assert "\\u00f6" in canon.decode() and "1e-05" in canon.decode()
    Ed25519PublicKey.from_public_bytes(base64.b64decode(sig["public_key"])).verify(base64.b64decode(sig["signature"]), canon)
    assert client.get("/api/public-key").json()["public_key"] == sig["public_key"]


def test_phase4_fixture_content():
    run = client.get(f"/api/runs/{dev_mock.SEED_ID}").json()
    assert {h["found_by"] for h in run["hits"]} == {"rules", "llm"}
    assert any(i["action"] == "redact_file_line" and i["locator"] == "file:app.log:40" for i in run["plan"]["items"])
    assert any(h["summary"].startswith("veto:") for h in [s for _, s in dev_mock.RUNS[dev_mock.SEED_ID].emitted])
