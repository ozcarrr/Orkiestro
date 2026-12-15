"""Real local Postgres (separate database ork_test), scripted fake LLM, no Gemini calls."""
import os
import re

import psycopg
import pytest

ADMIN = os.environ.get("ORK_TEST_ADMIN_URL", "postgresql://orkiestro:orkiestro@localhost:5433/orkiestro")
TEST_DB = "ork_test"
TEST_URL = ADMIN.rsplit("/", 1)[0] + "/" + TEST_DB

os.environ["DATABASE_URL"] = TEST_URL
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["ORK_RATE_PER_HOUR"] = "0"  # tests post many requests; test_rate_limit turns it on
os.environ["ORK_DEMO_ISOLATE"] = "0"   # no sandbox reset per request in tests; test_demo_isolation turns it on
os.environ["ORK_RUN_BUDGET_USD"] = "0.25"
import tempfile  # noqa: E402
os.environ["ORK_VAR_DIR"] = tempfile.mkdtemp(prefix="ork_test_var_")   # never the real var/
os.environ.pop("ORK_SIGNING_KEY", None)

from orkiestro import config, db, trace  # noqa: E402
from orkiestro.llm import LLM  # noqa: E402
from orkiestro import agents  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def database():
    with psycopg.connect(ADMIN, autocommit=True) as c:
        c.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        c.execute(f"CREATE DATABASE {TEST_DB}")
    db.close_all()
    db.migrate()
    db.migrate()  # idempotent
    yield
    db.close_all()


FIXTURE_SQL = """
INSERT INTO sandbox.customers (id, full_name, email, phone, street, city, country, birth_date) VALUES
 (1, 'Jane Doe', 'jane.doe@example.com', '+1 555 0100', '1 Main St', 'Springfield', 'US', '1990-01-01'),
 (2, 'Jane Doe', 'jane.doe@example.org', '+1 555 0999', '9 Elm St', 'Shelbyville', 'US', '1985-05-05'),
 (3, 'Bob Roe', 'bob.roe@example.com', '+1 555 0300', '3 Oak St', 'Capital City', 'US', '1970-03-03');
INSERT INTO sandbox.orders (id, order_number, customer_id, status, total_cents, shipping_name, shipping_address, created_at) VALUES
 (1, 'ORD-1001', 1, 'shipped', 5000, 'Jane Doe', '1 Main St', now()),
 (2, 'ORD-2002', 3, 'shipped', 7000, 'Bob Roe', '3 Oak St', now());
INSERT INTO sandbox.order_items (id, order_id, sku, quantity, price_cents) VALUES (1, 1, 'TENT', 1, 5000), (2, 2, 'BOOT', 1, 7000);
INSERT INTO sandbox.invoices (id, invoice_number, order_id, billing_name, billing_email, amount_cents, issued_at) VALUES
 (1, 'INV-1', 1, 'Jane Doe', 'jane.doe@example.com', 5000, '2026-01-01'),
 (2, 'INV-2', 2, 'Bob Roe', 'bob.roe@example.com', 7000, '2026-01-01');
INSERT INTO sandbox.analytics_events (id, email_sha256, customer_ref, event_type, page, occurred_at) VALUES
 (1, '{sha_jane}', NULL, 'page_view', '/home', now()),
 (2, NULL, 'cus_000001', 'click', '/cart', now()),
 (3, '{sha_bob}', 'cus_000003', 'click', '/cart', now());
INSERT INTO sandbox.support_tickets (id, customer_email, subject, body, created_at) VALUES
 (1, 'jane.doe@example.com', 'Late parcel', 'Where is my parcel?', now()),
 (2, NULL, 'Missing item', 'My order ORD-1001 never arrived.', now()),
 (3, NULL, 'Question', 'Hello, this is Jane Doe from Springfield asking about refunds.', now()),
 (4, 'bob.roe@example.com', 'Refund', 'Please refund ORD-2002.', now());
INSERT INTO sandbox.doc_chunks (id, source_ticket_id, chunk_index, content, embedding) VALUES
 (1, 1, 0, 'Where is my parcel?', '{vec}'),
 (2, 2, 0, 'My order ORD-1001 never arrived.', '{vec}'),
 (3, 3, 0, 'Jane Doe from Springfield asking about refunds.', '{vec}'),
 (4, 4, 0, 'Please refund ORD-2002.', '{vec}');
INSERT INTO sandbox.legal_holds (table_name, reason, retain_years) VALUES ('sandbox.invoices', 'tax records', 6);
"""


@pytest.fixture
def sandbox():
    """Fresh small sandbox with a fictional subject (Jane Doe) and decoys."""
    from orkiestro.agents import sha
    vec = "[" + ",".join(["1"] + ["0"] * 767) + "]"
    with db.pool().connection() as c:
        c.execute((config.ROOT / "sql" / "sandbox.sql").read_text())
        c.execute(FIXTURE_SQL.format(sha_jane=sha("jane.doe@example.com"), sha_bob=sha("bob.roe@example.com"), vec=vec))
        c.execute("SELECT orkiestro.grant_sandbox()")
    return None


class FakeLLM(LLM):
    """Scripted stand-in: no network. Same interface as LLM."""

    def __init__(self, run_id, discovery_calls=None):
        super().__init__(run_id)
        self.discovery_calls = discovery_calls if discovery_calls is not None else [
            ("run_select", {"sql": "select id, subject from sandbox.support_tickets"}),
            ("record_hit", {"locator": "pg:sandbox.support_tickets:3", "matched_value": "Jane Doe", "how_found": "name in body"}),
        ]
        self.calls = []

    def _tick(self, agent, label):
        trace.step(self.run_id, agent, "llm", f"fake {label}", {}, {}, 1000, 100, 0.0004, 10)

    verdict_override = None  # optional {locator_substring: verdict} to script resolver answers

    def structured(self, agent, label, prompt, model, system=None):
        self.calls.append(model.__name__)
        self._tick(agent, label)
        locs = re.findall(r"'locator': '(pg:[^']+)'", prompt)
        if model.__name__ == "Verdicts":
            def pick(loc):
                for k, v in (self.verdict_override or {}).items():
                    if k in loc:
                        return v
                return "decoy" if "customers" in loc else "match"
            return model(items=[{"locator": loc, "verdict": pick(loc),
                                 "confidence": 0.9, "evidence": ["scripted"]} for loc in locs])
        if model.__name__ == "PlanDraft":
            return model(items=[{"locator": loc, "action": "delete_chunk" if "doc_chunks" in loc else "delete_row",
                                 "columns": [], "reason": "scripted"} for loc in locs])
        raise AssertionError(model)

    def tool_loop(self, agent, system, goal, decls, execute, max_calls=25, should_stop=None):
        self._tick(agent, "loop")
        for name, args in self.discovery_calls[:max_calls]:
            execute(name, args)
        return len(self.discovery_calls)

    def embed(self, texts):
        return [[0.0] * 767 + [1.0] for _ in texts]


@pytest.fixture
def make_run():
    def _make(email="jane.doe@example.com", name="Jane Doe", regime="GDPR"):
        from orkiestro import pipeline
        rid, run = pipeline.create_request({"email": email, "full_name": name, "phone": "+1 555 0100"}, regime)
        return rid, run
    return _make


@pytest.fixture
def exports():
    """Fresh export files for Jane (line 3 of the CSV and lines 2, 4 of the log), plus look-alikes."""
    import shutil
    from pathlib import Path
    d = Path(os.environ["ORK_VAR_DIR"]) / "exports"
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    (d / "marketing_export.csv").write_text("email,first_name,segment\nbob.roe@example.com,Bob,vip\njane.doe@example.com,Jane,outdoor\n"
                                            "xjane.doe@example.com.au,Other,new\n")
    (d / "app.log").write_text("2026-11-01T06:00:00Z INFO boot\n2026-11-01T06:01:00Z INFO login email=JANE.DOE@example.com ref=cus_000001\n"
                               "2026-11-01T06:02:00Z INFO sync customer_ref=cus_000003\n2026-11-01T06:03:00Z INFO sync customer_ref=cus_000001\n"
                               "2026-11-01T06:04:00Z INFO ref cus_0000011 other\n")
    (Path(os.environ["ORK_VAR_DIR"]) / "manifests").mkdir(exist_ok=True)
    (Path(os.environ["ORK_VAR_DIR"]) / "manifests" / "secret.json").write_text("{}")
    yield d
    shutil.rmtree(d, ignore_errors=True)
