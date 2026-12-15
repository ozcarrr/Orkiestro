import json
import re

import pytest

SEEDS = [0, 1, 2, 3, 101]
TABLES = ["customers", "orders", "order_items", "invoices", "analytics_events",
          "support_tickets", "doc_chunks", "legal_holds"]


def dump(conn):
    out = {}
    for t in TABLES:
        out[t] = conn.execute(f"SELECT t::text FROM sandbox.{t} t ORDER BY id").fetchall()
    return out


def pg_locs(m, key):
    return [(x["locator"].split(":")[1], int(x["locator"].split(":")[2]))
            for x in m[key] if x["locator"].startswith("pg:")]


def subject_ids(m, conn):
    s = m["subject"]
    orders = [r[0] for r in conn.execute(
        "SELECT order_number FROM sandbox.orders WHERE customer_id=%s ORDER BY id", (s["customer_id"],))]
    return dict(email=s["email"], name=s["full_name"], phone=s["phone"],
                ref="cus_%06d" % s["customer_id"],
                sha=__import__("hashlib").sha256(s["email"].strip().lower().encode()).hexdigest(),
                orders=orders)


def test_seed0_fixed_subject(build):
    m, ex, mf, conn = build(0)
    assert m["subject"]["full_name"] == "Jane Doe"
    assert m["subject"]["email"] == "jane.doe@example.com"
    row = conn.execute("SELECT full_name, email FROM sandbox.customers WHERE id=%s",
                       (m["subject"]["customer_id"],)).fetchone()
    assert row == ("Jane Doe", "jane.doe@example.com")
    names = {r[0] for r in conn.execute("SELECT full_name FROM sandbox.customers")}
    assert "Janet Doe" in names


@pytest.mark.parametrize("seed", [0, 5])
def test_deterministic(build, seed):
    m1, ex1, mf1, c1 = build(seed, "a")
    d1 = dump(c1)
    files1 = {p.name: p.read_bytes() for p in ex1.iterdir()}
    mjson1 = (mf1 / f"seed-{seed}.json").read_text()
    m2, ex2, mf2, c2 = build(seed, "b")
    d2 = dump(c2)
    assert m1 == m2
    assert mjson1 == (mf2 / f"seed-{seed}.json").read_text()
    assert d1 == d2
    assert files1 == {p.name: p.read_bytes() for p in ex2.iterdir()}


def test_different_seeds_differ(build):
    m1, *_ = build(1, "a")
    m2, *_ = build(2, "b")
    assert m1["subject"]["email"] != m2["subject"]["email"]


@pytest.mark.parametrize("seed", SEEDS)
def test_manifest_locators_exist(build, seed):
    m, ex, mf, conn = build(seed)
    ids = subject_ids(m, conn)
    for item in m["planted"] + m["decoys"]:
        loc = item["locator"]
        if loc.startswith("pg:"):
            _, table, pk = loc.split(":")
            assert table.startswith("sandbox.")
            n = conn.execute(f"SELECT count(*) FROM {table} WHERE id=%s", (int(pk),)).fetchone()[0]
            assert n == 1, loc
        else:
            _, path, line = loc.split(":")
            lines = (ex / path).read_text().split("\n")
            text = lines[int(line) - 1].lower()
            assert ids["email"].lower() in text or ids["ref"] in text, loc
    # decoys never also planted
    assert not ({x["locator"] for x in m["decoys"]} & {x["locator"] for x in m["planted"]})
    assert len({x["locator"] for x in m["planted"]}) == len(m["planted"])


@pytest.mark.parametrize("seed", SEEDS)
def test_planted_structure(build, seed):
    m, ex, mf, conn = build(seed)
    ids = subject_ids(m, conn)
    kinds = {}
    for x in m["planted"]:
        kinds.setdefault(x["kind"], []).append(x["locator"])
    assert len(kinds["direct"]) == 3  # customer row + 2 tickets
    assert len(ids["orders"]) in (2, 3)
    assert len(kinds["fk_child"]) >= 2 * len(ids["orders"])
    assert len(kinds["legal_hold"]) >= 1
    assert len(kinds["no_fk_copy"]) >= 3
    assert len(kinds["mention_by_order_number"]) == 1
    assert len(kinds["mention_by_name"]) == 1
    assert len(kinds["file_copy"]) >= 2
    # mention_by_order_number: NULL email, exactly one of the subject's order numbers, no email
    tid = int(kinds["mention_by_order_number"][0].split(":")[2])
    email, body = conn.execute("SELECT customer_email, body FROM sandbox.support_tickets WHERE id=%s", (tid,)).fetchone()
    assert email is None
    assert sum(o in body for o in ids["orders"]) == 1
    assert ids["email"] not in body and ids["name"] not in body
    # mention_by_name: NULL email, name and city
    tid = int(kinds["mention_by_name"][0].split(":")[2])
    email, body = conn.execute("SELECT customer_email, body FROM sandbox.support_tickets WHERE id=%s", (tid,)).fetchone()
    city = conn.execute("SELECT city FROM sandbox.customers WHERE id=%s", (m["subject"]["customer_id"],)).fetchone()[0]
    assert email is None and ids["name"] in body and city in body
    # every chunk of a subject ticket is planted, and only those
    subj_tickets = {int(l.split(":")[2]) for k in ("direct", "mention_by_order_number", "mention_by_name", "mention_by_phone")
                    for l in kinds[k] if "support_tickets" in l}
    chunk_ids = {int(l.split(":")[2]) for l in kinds["lineage_chunk"]}
    db_chunks = {r[0] for r in conn.execute("SELECT id FROM sandbox.doc_chunks WHERE source_ticket_id = ANY(%s)",
                                            (list(subj_tickets),))}
    assert chunk_ids == db_chunks and len(chunk_ids) >= 2 * len(subj_tickets) - 1
    # analytics copies carry the right hash / ref
    for l in kinds["no_fk_copy"]:
        h, r = conn.execute("SELECT email_sha256, customer_ref FROM sandbox.analytics_events WHERE id=%s",
                            (int(l.split(":")[2]),)).fetchone()
        assert h == ids["sha"] or r == ids["ref"]
        assert h in (None, ids["sha"]) and r in (None, ids["ref"])
    # hard kinds: reachable only by reasoning over the schema, never by an exact-string sweep
    phone_digits = "".join(ch for ch in m["subject"]["phone"] if ch.isdigit())[-7:]
    assert len(kinds["mention_by_phone"]) == 1
    tid = int(kinds["mention_by_phone"][0].split(":")[2])
    email, body = conn.execute("SELECT customer_email, body FROM sandbox.support_tickets WHERE id=%s", (tid,)).fetchone()
    assert email is None and m["subject"]["phone"] not in body and ids["name"] not in body
    assert phone_digits in "".join(ch for ch in body if ch.isdigit())
    assert not any(o in body for o in ids["orders"])
    assert len(kinds["variant_email_copy"]) == 1
    nid = int(kinds["variant_email_copy"][0].split(":")[2])
    nl_email = conn.execute("SELECT email FROM sandbox.newsletter_subscribers WHERE id=%s", (nid,)).fetchone()[0]
    local, dom = ids["email"].split("@")
    assert nl_email.startswith(local + "+") and nl_email.endswith("@" + dom) and ids["email"] not in nl_email
    sess = {int(l.split(":")[2]) for l in kinds["session_copy"]}
    via_events = {r[0] for r in conn.execute(
        "SELECT s.id FROM sandbox.web_sessions s JOIN sandbox.analytics_events e USING (session_key) "
        "WHERE e.email_sha256 = %s OR e.customer_ref = %s", (ids["sha"], ids["ref"]))}
    assert sess and sess == via_events
    assert conn.execute("SELECT count(*) FROM sandbox.analytics_events WHERE session_key IS NULL").fetchone()[0] == 0
    assert conn.execute("SELECT table_name, reason, retain_years FROM sandbox.legal_holds").fetchall() == \
        [("sandbox.invoices", "tax records", 6)]
    # manifest is not in the exports dir or database
    assert not any("seed-" in p.name for p in ex.iterdir())


@pytest.mark.parametrize("seed", SEEDS)
def test_decoys_clean(build, seed):
    m, ex, mf, conn = build(seed)
    ids = subject_ids(m, conn)
    assert len(m["decoys"]) == 4
    assert {x["kind"] for x in m["decoys"]} == {"same_name_other_email", "similar_name",
                                               "email_near_miss", "same_address_other_person"}
    for x in m["decoys"]:
        cid = int(x["locator"].split(":")[2])
        cust = conn.execute("SELECT * FROM sandbox.customers WHERE id=%s", (cid,)).fetchone()
        assert ids["email"].lower() not in " ".join(str(v) for v in cust).lower()
        email = conn.execute("SELECT email FROM sandbox.customers WHERE id=%s", (cid,)).fetchone()[0]
        assert email.lower() != ids["email"].lower()
        # rows owned by the decoy
        blobs = [r[0] for r in conn.execute(
            "SELECT t::text FROM sandbox.orders t WHERE customer_id=%s", (cid,))]
        blobs += [r[0] for r in conn.execute(
            "SELECT t::text FROM sandbox.order_items t JOIN sandbox.orders o ON o.id=t.order_id "
            "WHERE o.customer_id=%s", (cid,))]
        blobs += [r[0] for r in conn.execute(
            "SELECT t::text FROM sandbox.invoices t JOIN sandbox.orders o ON o.id=t.order_id "
            "WHERE o.customer_id=%s", (cid,))]
        blobs += [r[0] for r in conn.execute(
            "SELECT t::text FROM sandbox.support_tickets t WHERE customer_email=%s", (email,))]
        blobs += [r[0] for r in conn.execute(
            "SELECT c.content FROM sandbox.doc_chunks c JOIN sandbox.support_tickets t ON t.id=c.source_ticket_id "
            "WHERE t.customer_email=%s", (email,))]
        blobs += [r[0] for r in conn.execute(
            "SELECT t::text FROM sandbox.analytics_events t WHERE customer_ref=%s OR email_sha256=%s",
            ("cus_%06d" % cid, __import__("hashlib").sha256(email.lower().encode()).hexdigest()))]
        low = "\n".join(blobs).lower()
        assert ids["email"].lower() not in low
        assert ids["name"].lower() not in low
        assert ids["sha"] not in low and ids["ref"] not in low
        for o in ids["orders"]:
            assert o.lower() not in low
    # distinguishing attributes
    rows = {x["kind"]: conn.execute("SELECT full_name, email, phone, city, street FROM sandbox.customers WHERE id=%s",
                                    (int(x["locator"].split(":")[2]),)).fetchone() for x in m["decoys"]}
    s = conn.execute("SELECT full_name, email, phone, city, street FROM sandbox.customers WHERE id=%s",
                     (m["subject"]["customer_id"],)).fetchone()
    sn = rows["same_name_other_email"]
    assert sn[0] == s[0] and sn[1] != s[1] and sn[2] != s[2] and sn[3] != s[3]
    assert rows["similar_name"][0] != s[0]
    assert rows["same_address_other_person"][4] == s[4] and rows["same_address_other_person"][0] != s[0]
    a, b = rows["email_near_miss"][1], s[1]
    assert len(a) == len(b) and sum(x != y for x, y in zip(a, b)) == 1


def row_texts(conn, table):
    return conn.execute(f"SELECT id, (to_jsonb(t) - 'embedding')::text FROM sandbox.{table} t ORDER BY id").fetchall()


def sweep_violations(m, ex, conn):
    """Rows or file lines mentioning a subject identifier that are not in manifest.planted.
    Decoy customer rows may carry the full name (same-name decoy); nothing may carry the email."""
    ids = subject_ids(m, conn)
    planted = {x["locator"] for x in m["planted"]}
    decoy_cust = {x["locator"] for x in m["decoys"]}
    needles = {"email": ids["email"].lower(), "name": ids["name"].lower(), "phone": ids["phone"],
               "sha": ids["sha"], "ref": ids["ref"], **{f"order{i}": o.lower() for i, o in enumerate(ids["orders"])}}
    bad = []
    for table in TABLES:
        for rid, blob in row_texts(conn, table):
            loc = f"pg:sandbox.{table}:{rid}"
            low = blob.lower()
            hits = [k for k, v in needles.items() if v.lower() in low]
            if hits and loc not in planted and not (loc in decoy_cust and hits == ["name"]):
                bad.append((loc, hits))
    for fname in ["marketing_export.csv", "app.log"]:
        for n, line in enumerate((ex / fname).read_text().split("\n"), 1):
            low = line.lower()
            if (ids["email"].lower() in low or ids["ref"] in low or ids["name"].lower() in low) \
                    and f"file:{fname}:{n}" not in planted:
                bad.append((f"file:{fname}:{n}", ["identifier"]))
    return bad


@pytest.mark.parametrize("seed", SEEDS)
def test_full_sweep_background_clean(build, seed):
    m, ex, mf, conn = build(seed)
    assert sweep_violations(m, ex, conn) == []


def test_sweep_detects_leaks(build):
    """Negative control: the sweep must flag a leaked copy."""
    m, ex, mf, conn = build(0)
    assert sweep_violations(m, ex, conn) == []
    conn.execute("INSERT INTO sandbox.support_tickets (customer_email, subject, body, created_at) "
                 "VALUES (NULL, 's', 'please remove Jane Doe', now())")
    with open(ex / "app.log", "a") as fh:
        fh.write("2026-12-01T00:00:00Z INFO leak email=jane.doe@example.com\n")
    bad = sweep_violations(m, ex, conn)
    assert len(bad) == 2


@pytest.mark.parametrize("seed", SEEDS)
def test_background_uniqueness(build, seed):
    m, ex, mf, conn = build(seed)
    s = m["subject"]
    n = conn.execute("SELECT count(*) FROM sandbox.customers").fetchone()[0]
    assert 200 <= n <= 215
    # subject full name only on the subject and the same-name decoy
    assert conn.execute("SELECT count(*) FROM sandbox.customers WHERE lower(full_name)=lower(%s)",
                        (s["full_name"],)).fetchone()[0] == 2
    assert conn.execute("SELECT count(*) FROM sandbox.customers WHERE phone=%s", (s["phone"],)).fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM sandbox.customers WHERE lower(email)=lower(%s)", (s["email"],)).fetchone()[0] == 1
    bad = conn.execute("SELECT email FROM sandbox.customers WHERE email !~* '@example\\.(com|org|net)$'").fetchall()
    assert bad == []
    bad = conn.execute("SELECT billing_email FROM sandbox.invoices WHERE billing_email !~* '@example\\.(com|org|net)$'").fetchall()
    assert bad == []
    bad = conn.execute("SELECT customer_email FROM sandbox.support_tickets WHERE customer_email !~* '@example\\.(com|org|net)$'").fetchall()
    assert bad == []
    for line in (ex / "marketing_export.csv").read_text().split("\n")[1:]:
        if line:
            assert re.search(r"@example\.(com|org|net),", line)
    assert (ex / "marketing_export.csv").read_text().split("\n")[0] == "email,first_name,segment"
    # chunks: about 2 per ticket, all vectors 768-d
    t = conn.execute("SELECT count(*) FROM sandbox.support_tickets").fetchone()[0]
    c = conn.execute("SELECT count(*) FROM sandbox.doc_chunks").fetchone()[0]
    assert 1.5 * t <= c <= 2 * t
    assert conn.execute("SELECT count(*) FROM sandbox.doc_chunks WHERE vector_dims(embedding) <> 768").fetchone()[0] == 0


@pytest.mark.skipif(not __import__("os").environ.get("SANDBOX_ALL_SEEDS"), reason="set SANDBOX_ALL_SEEDS=1")
@pytest.mark.parametrize("seed", list(range(1, 21)) + list(range(101, 151)))
def test_all_eval_seeds_sweep(build, seed):
    m, ex, mf, conn = build(seed)
    assert sweep_violations(m, ex, conn) == []
    assert len(m["decoys"]) == 4
