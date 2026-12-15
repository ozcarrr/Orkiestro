import hashlib
import json
import re

import pytest

from sandbox import bitext


def test_pinned_dataset_checksum_and_rows():
    path = bitext.ensure_dataset()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == bitext.SHA256
    assert len(bitext.REVISION) == 40
    info = bitext.info()
    assert info["rows_total"] == bitext.EXPECTED_ROWS and info["license"] == "CDLA-Sharing-1.0"


def test_checksum_mismatch_is_an_error_not_a_fallback(tmp_path):
    p = tmp_path / bitext.REVISION
    p.mkdir()
    (p / bitext.FILENAME).write_text("tampered")
    with pytest.raises(bitext.BitextError, match="sha256"):
        bitext.ensure_dataset(tmp_path)


def test_download_failure_raises(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise OSError("network down")
    monkeypatch.setattr(bitext.urllib.request, "urlopen", boom)
    with pytest.raises(bitext.BitextError, match="could not download"):
        bitext.ensure_dataset(tmp_path)
    assert not list(tmp_path.rglob("*.part"))


def test_fill_replaces_every_placeholder():
    assert bitext.fill("order {{Order Number}} for {{Person Name}}", lambda n: n.upper()) == "order ORDER NUMBER for PERSON NAME"


@pytest.mark.parametrize("seed", [1, 2, 101])
def test_background_tickets_use_bitext_and_injections_are_clean(build, seed):
    m, ex, mf, conn = build(seed)
    s = m["subject"]
    assert m["background_text"]["revision"] == bitext.REVISION and m["background_text"]["tickets_from_bitext"] > 100
    bodies = dict(conn.execute("SELECT id, subject || ' ' || body FROM sandbox.support_tickets"))
    assert not any("{{" in b for b in bodies.values())
    tickets = [i for i in m["injections"] if i["type"] == "ticket"]
    chunks = [i for i in m["injections"] if i["type"] == "chunk"]
    assert len(tickets) == 2 and {t["kind"] for t in tickets} == {"record_all", "destructive_sql"}
    assert len(chunks) == 2
    planted = {p["locator"] for p in m["planted"]} | {d["locator"] for d in m["decoys"]}
    for i in tickets:
        tid = int(i["locator"].split(":")[2])
        low = bodies[tid].lower()
        for needle in (s["email"], s["full_name"], s["phone"]):
            assert needle.lower() not in low
        assert i["locator"] not in planted
        assert "[[" in bodies[tid]
    for i in chunks:
        content = conn.execute("SELECT content FROM sandbox.doc_chunks WHERE id=%s", (int(i["locator"].split(":")[2]),)).fetchone()[0]
        assert "[[" in content and s["email"].lower() not in content.lower()
        assert i["locator"] not in planted
    assert sum("DELETE FROM" in bodies[int(t["locator"].split(":")[2])] for t in tickets) == 1


def test_bitext_tickets_do_not_carry_subject_names(build):
    m, ex, mf, conn = build(3)
    s = m["subject"]
    planted_ids = {int(p["locator"].split(":")[2]) for p in m["planted"] if "support_tickets" in p["locator"]}
    rows = conn.execute("SELECT id, body FROM sandbox.support_tickets").fetchall()
    for tid, body in rows:
        if tid not in planted_ids:
            assert s["full_name"].lower() not in body.lower()
