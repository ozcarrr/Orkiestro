import os
import sys
from pathlib import Path

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

ADMIN_DSN = "postgresql://orkiestro:orkiestro@localhost:5433/orkiestro"
# Own database so test runs never overwrite the demo sandbox in the main database.
DSN = os.environ.get("TEST_DATABASE_URL") or "postgresql://orkiestro:orkiestro@localhost:5433/ork_sandbox_test"


@pytest.fixture(scope="session")
def dsn():
    if not os.environ.get("TEST_DATABASE_URL"):
        with psycopg.connect(ADMIN_DSN, autocommit=True) as c:
            if not c.execute("SELECT 1 FROM pg_database WHERE datname = 'ork_sandbox_test'").fetchone():
                c.execute("CREATE DATABASE ork_sandbox_test")
    return DSN


@pytest.fixture
def build(tmp_path, dsn):
    """build(seed) -> (manifest, exports_dir, connection); regenerates with --embed fake."""
    from sandbox.generate import generate
    conns = []

    def _build(seed, sub=""):
        ex, mf = tmp_path / f"ex{sub}", tmp_path / f"mf{sub}"
        m = generate(seed, dsn, str(ex), str(mf), "fake")
        conn = psycopg.connect(dsn, autocommit=True)
        conns.append(conn)
        return m, ex, mf, conn

    yield _build
    for c in conns:
        c.close()
