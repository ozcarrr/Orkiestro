"""Connection pools for the three database roles, and the SQL migration."""
import threading
import time

import psycopg

from psycopg.conninfo import make_conninfo
from psycopg.rows import tuple_row
from psycopg_pool import ConnectionPool

from . import config

SQL_FILE = config.ROOT / "sql" / "orkiestro.sql"
_pools: dict[str, ConnectionPool] = {}
_lock = threading.Lock()


def dsn(kind: str) -> str:
    base = config.database_url()
    if kind == "owner":
        return base
    user = {"reader": "ork_reader", "executor": "ork_executor"}[kind]
    pw = config.reader_password() if kind == "reader" else config.executor_password()
    return make_conninfo(base, user=user, password=pw)


def _reset(conn) -> None:
    conn.row_factory = tuple_row   # callers may set dict_row on a pooled connection


def pool(kind: str = "owner") -> ConnectionPool:
    with _lock:
        if kind not in _pools:
            p = ConnectionPool(dsn(kind), min_size=1, max_size=8, open=False,
                               kwargs={"connect_timeout": 10}, check=ConnectionPool.check_connection,
                               reset=_reset)
            p.open(wait=True, timeout=15)
            _pools[kind] = p
        return _pools[kind]


def close_all() -> None:
    with _lock:
        for p in _pools.values():
            p.close()
        _pools.clear()


def _retry(fn) -> None:
    """Concurrent DDL (a generator run dropping schema sandbox, another migrate) can fail with
    'tuple concurrently deleted'; retry a few times."""
    for attempt in range(5):
        try:
            return fn()
        except psycopg.errors.InternalError_:
            if attempt == 4:
                raise
            time.sleep(1 + attempt)


def migrate() -> None:
    """Apply sql/orkiestro.sql as the owner. Passwords travel as session settings, never in the file."""
    def go():
        with pool("owner").connection() as c:
            c.execute("SELECT pg_advisory_xact_lock(727002)")
            c.execute("SELECT set_config('ork.reader_password', %s, false), set_config('ork.executor_password', %s, false)",
                      (config.reader_password(), config.executor_password()))
            c.execute(SQL_FILE.read_text())
            c.commit()
    _retry(go)


def grant_sandbox() -> None:
    """Re-apply read grants (the generator drops and recreates schema sandbox)."""
    def go():
        with pool("owner").connection() as c:
            c.execute("SELECT orkiestro.grant_sandbox()")
    _retry(go)
