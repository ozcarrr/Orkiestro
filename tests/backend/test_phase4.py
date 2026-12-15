import json
import os
import time

import psycopg
import pytest
from fastapi.testclient import TestClient

from tests.backend.conftest import FakeLLM
from orkiestro import config, files, llm as llm_mod, pipeline, signing, verify, worker
from orkiestro.app import app
from tests.backend.test_pipeline import q


def run_to_approval(make_run):
    _, run = make_run()
    fl = FakeLLM(run)
    worker.drain(fl)
    return run, fl


def test_path_traversal_rejected(sandbox, exports, tmp_path):
    (tmp_path / "outside.txt").write_text("jane.doe@example.com")
    os.symlink(tmp_path / "outside.txt", exports / "link.txt")
    os.symlink(exports.parent / "manifests", exports / "mlink")
    for bad in ["../manifests/secret.json", "/etc/passwd", "..", "a/../../manifests/secret.json", "link.txt", "mlink/secret.json", ""]:
        with pytest.raises(ValueError):
            files.safe_path(bad)
        assert bad == "" or files.grep("jane.doe", bad)["matches"] == []
        assert files.read_line(f"file:{bad}:1") is None
    listed = [f["path"] for f in files.list_files()["files"]]
    assert sorted(listed) == ["app.log", "marketing_export.csv"]
    assert all("outside" not in m["snippet"] for m in files.grep("jane.doe")["matches"] if m["locator"].startswith("file:link"))
    with pytest.raises(ValueError):
        files.redact_line("file:../manifests/secret.json:1")


def test_files_pipeline_redacts_in_place(sandbox, exports, make_run):
    csv_before, log_before = (exports / "marketing_export.csv").read_text(), (exports / "app.log").read_text()
    run, _ = run_to_approval(make_run)
    view = pipeline.run_view(run)
    v = {h["locator"]: h for h in view["hits"]}
    for loc in ("file:marketing_export.csv:3", "file:app.log:2", "file:app.log:4"):
        assert v[loc]["verdict"] == "match" and v[loc]["found_by"] == "rules"
    assert v["file:marketing_export.csv:4"]["verdict"] == "decoy"    # xjane...au only contains the email as a substring
    assert v["file:app.log:5"]["verdict"] == "decoy"                 # cus_0000011 is another reference
    assert v["pg:sandbox.support_tickets:3"]["found_by"] == "rules"   # the name sweep found it before the LLM recorded it
    items = {i["locator"]: i for i in view["plan"]["items"]}
    assert items["file:app.log:2"]["action"] == "redact_file_line" and items["file:app.log:2"]["added_by"] == "rule"
    assert (exports / "app.log").read_text() == log_before            # nothing written before approval
    pipeline.approve(view["plan"]["plan_id"], "tester")
    worker.drain(FakeLLM(run))
    view = pipeline.run_view(run)
    assert view["status"] == "completed" and view["report"]["summary"]["residuals"] == 0
    csv_after, log_after = (exports / "marketing_export.csv").read_text().split("\n"), (exports / "app.log").read_text().split("\n")
    assert csv_after == csv_before.split("\n")[:2] + [",,"] + csv_before.split("\n")[3:]
    assert len(log_after) == len(log_before.split("\n"))
    assert log_after[1] == log_after[3] == files.MARKER and log_after[0] == log_before.split("\n")[0]
    assert log_after[2] == log_before.split("\n")[2]
    assert log_after[4] == log_before.split("\n")[4]
    ledger = q("select count(*) from orkiestro.ledger where entry->>'action'='redact_file_line' and entry->>'plan_id'=%s", view["plan"]["plan_id"])
    assert ledger[0][0] == 3
    assert files.redact_line("file:app.log:2") == "already_redacted"   # idempotent
    assert files.redact_line("file:marketing_export.csv:3") == "already_redacted"
    with pytest.raises(ValueError):
        files.redact_line("file:marketing_export.csv:1")               # header is never redacted
    assert [h["found_by"] for h in view["hits"]]
    assert signing.verify(view["report"], signing.public_key_b64())


def _item(plan_id, locator="file:app.log:2"):
    return q("select id from orkiestro.plan_items where plan_id=%s and locator=%s", plan_id, locator)[0][0]


def authorize(item_id):
    with __import__("orkiestro.db", fromlist=["x"]).pool("executor").connection() as c:
        return c.execute("select orkiestro.authorize_plan_item(%s)", (item_id,)).fetchone()[0]


def test_authorize_refuses_before_approval_and_after_alteration(sandbox, exports, make_run):
    run, _ = run_to_approval(make_run)
    plan = pipeline.run_view(run)["plan"]["plan_id"]
    item = _item(plan)
    with pytest.raises(psycopg.Error, match="plan not approved"):
        authorize(item)
    assert q("select status from orkiestro.plan_items where id=%s", item)[0][0] == "planned"
    pipeline.approve(plan, "tester")
    with __import__("orkiestro.db", fromlist=["x"]).pool().connection() as c:   # alter the approved plan
        c.execute("update orkiestro.plan_items set columns = '{x}' where id = %s", (_item(plan, "file:app.log:4"),))
    with pytest.raises(psycopg.Error, match="plan changed after approval"):
        authorize(item)
    assert q("select status from orkiestro.plan_items where id=%s", item)[0][0] == "planned"
    assert q("select count(*) from orkiestro.ledger where entry->>'item_id'=%s", str(item))[0][0] == 0


def test_signature_valid_and_tampered_fails(sandbox, exports, make_run, tmp_path):
    run, _ = run_to_approval(make_run)
    pipeline.approve(pipeline.run_view(run)["plan"]["plan_id"], "tester")
    worker.drain(FakeLLM(run))
    rep = pipeline.run_view(run)["report"]
    pub = TestClient(app).get("/api/public-key").json()
    assert rep["signature"]["alg"] == "ed25519" and signing.verify(rep, pub["public_key"])
    assert pub == {"alg": "ed25519", "public_key": rep["signature"]["public_key"]}
    path = tmp_path / "r.json"
    path.write_text(json.dumps(rep))
    assert verify.main([str(path), "--public-key", pub["public_key"]]) == 0
    with pytest.raises(SystemExit):
        verify.main([str(path)])                     # a trusted key is required
    bad = json.loads(json.dumps(rep))
    bad["summary"]["residuals"] = 99
    assert not signing.verify(bad, pub["public_key"])
    path.write_text(json.dumps(bad))
    assert verify.main([str(path), "--public-key", pub["public_key"]]) == 1
    other = signing.base64.b64encode(os.urandom(32)).decode()   # wrong public key
    assert not signing.verify(rep, other)
    # a forged report signed with an attacker's own key, which it embeds, must not verify
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    k = Ed25519PrivateKey.generate()
    forged = json.loads(json.dumps(rep))
    forged["summary"]["residuals"] = 0
    forged["summary"]["actioned"] = 999
    data = signing.canonical(forged)
    forged["signature"] = {"alg": "ed25519", "signed_sha256": signing.hashlib.sha256(data).hexdigest(),
                           "public_key": signing.base64.b64encode(k.public_key().public_bytes(
                               serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode(),
                           "signature": signing.base64.b64encode(k.sign(data)).decode()}
    assert not signing.verify(forged, pub["public_key"])
    path.write_text(json.dumps(forged))
    assert verify.main([str(path), "--public-key", pub["public_key"]]) == 1

def test_env_signing_key_used(monkeypatch):
    seed = signing.base64.b64encode(bytes(range(32))).decode()
    monkeypatch.setenv("ORK_SIGNING_KEY", seed)
    s = signing.sign({"a": 1})
    assert signing.verify(s, signing.public_key_b64())
    monkeypatch.setenv("ORK_SIGNING_KEY", "x" * 43)          # a host-generated secret that is not a 32-byte seed
    t = signing.sign({"a": 1})
    assert signing.verify(t, signing.public_key_b64()) and t["signature"]["public_key"] != s["signature"]["public_key"]


def test_llm_timeout_cuts_off_hung_call(sandbox, make_run, monkeypatch):
    monkeypatch.setenv("ORK_LLM_TIMEOUT_S", "0.3")
    monkeypatch.setattr(llm_mod, "_sleep", lambda s: None)
    _, run = make_run()
    n = {"calls": 0}

    class Slow(llm_mod.LLM):
        def _call(self, req):
            n["calls"] += 1
            if n["calls"] <= 2:
                time.sleep(5)        # a hung HTTP call
            return {"usage": {}, "choices": [{"message": {"role": "assistant", "content": "ok"}}]}
    t0 = time.time()
    r = Slow(run).generate("discovery", "t", {"messages": [{"role": "user", "content": "x"}]})
    assert llm_mod.message_of(r)["content"] == "ok" and n["calls"] == 3 and time.time() - t0 < 3
    retries = q("select count(*) from orkiestro.trace_steps where run_id=%s and kind='retry' and summary like %s", run, "%TimeoutError%")
    assert retries[0][0] == 2
    assert config.llm_timeout() == 0.3
    monkeypatch.delenv("ORK_LLM_TIMEOUT_S")
    assert config.llm_timeout() == 12


def test_found_by_llm(sandbox, make_run):
    _, run = make_run()
    fl = FakeLLM(run, discovery_calls=[("record_hit", {"locator": "pg:sandbox.support_tickets:4", "matched_value": "x", "how_found": "guess"})])
    worker.drain(fl)
    v = {h["locator"]: h["found_by"] for h in pipeline.run_view(run)["hits"]}
    assert v["pg:sandbox.support_tickets:4"] == "llm" and v["pg:sandbox.customers:1"] == "rules"


def test_503_while_seeding_and_failure_never_crashes(monkeypatch):
    from orkiestro import app as appmod
    c = TestClient(app)
    body = {"identifiers": {"email": "a@example.com"}, "regime": "GDPR"}
    monkeypatch.setitem(appmod.SEED, "state", "seeding")
    assert c.get("/healthz").json() == {"ok": True, "demo_data": "seeding"}
    for r in (c.post("/api/requests", json=body), c.post("/api/demo/reset")):
        assert r.status_code == 503 and "being prepared" in r.json()["error"]
    # a failing seed function: state failed with the error, one retry, no exception escapes
    calls = []

    def boom(force=False):
        calls.append(1)
        raise RuntimeError("429 quota")
    monkeypatch.setattr(appmod, "seed_demo", boom)
    appmod._seed_background(retry_s=0)
    assert len(calls) == 2 and appmod.SEED["state"] == "failed"
    r = c.post("/api/requests", json=body)
    assert r.status_code == 503 and "429 quota" in r.json()["error"]
    assert c.get("/healthz").json()["demo_data"] == "failed"
    monkeypatch.setattr(appmod, "seed_demo", lambda force=False: True)
    appmod._seed_background(retry_s=0)
    assert appmod.SEED["state"] == "ready" and c.post("/api/requests", json=body).status_code == 201
