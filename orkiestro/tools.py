"""Discovery tools. Every query runs as ork_reader (read-only role, 5 s timeout)."""
import re

import psycopg
import psycopg.rows
from psycopg import sql

from . import db, files

ROW_CAP = 200
TEXT_TYPES = ("text", "character varying")


def _reader():
    return db.pool("reader").connection()


def _like(value: str) -> str:
    return "%" + value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def tables() -> dict[str, list[tuple[str, str]]]:
    with _reader() as c:
        rows = c.execute("""SELECT table_name, column_name, data_type FROM information_schema.columns
                            WHERE table_schema = 'sandbox' ORDER BY table_name, ordinal_position""").fetchall()
    out: dict[str, list] = {}
    for t, col, typ in rows:
        out.setdefault(t, []).append((col, typ))
    return out


def list_tables() -> dict:
    return {"tables": {t: [c for c, _ in cols] for t, cols in tables().items()}}


def describe_table(table: str) -> dict:
    table = table.removeprefix("sandbox.")
    cols = tables().get(table)
    if cols is None:
        return {"error": f"unknown table {table}"}
    with _reader() as c:
        fks = c.execute("""SELECT a.attname, cf.relname FROM pg_constraint k
              JOIN pg_class ct ON ct.oid = k.conrelid JOIN pg_namespace n ON n.oid = ct.relnamespace
              JOIN pg_class cf ON cf.oid = k.confrelid
              JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1]
              WHERE k.contype = 'f' AND n.nspname = 'sandbox' AND ct.relname = %s""", (table,)).fetchall()
        n = c.execute(sql.SQL("SELECT count(*) FROM sandbox.{}").format(sql.Identifier(table))).fetchone()[0]
        note = c.execute("SELECT obj_description(to_regclass(%s), 'pg_class')", (f"sandbox.{table}",)).fetchone()[0]
    out = {"table": table, "columns": [{"name": c, "type": t} for c, t in cols],
           "foreign_keys": [{"column": a, "references": r} for a, r in fks], "row_count": n}
    if note:
        out["comment"] = note  # schema documentation written by the data owner (still untrusted text)
    return out


def run_select(query: str) -> dict:
    q = query.strip().rstrip(";").strip()
    if not re.match(r"(?is)^(select|with)\b", q) or ";" in q:
        return {"error": "only a single SELECT or WITH statement is allowed"}
    try:
        with _reader() as c:
            c.read_only = True
            with c.cursor() as cur:
                # unqualified names resolve to the sandbox; transaction-local, undone by the rollback below
                cur.execute("SELECT set_config('search_path', 'sandbox', true)")
                cur.execute(q, prepare=True)  # extended protocol: multiple statements are impossible
                cols = [d.name for d in cur.description or []]
                rows = cur.fetchmany(ROW_CAP + 1)
            c.rollback()
    except psycopg.Error as e:
        return {"error": str(e).splitlines()[0]}
    trunc = len(rows) > ROW_CAP
    return {"columns": cols, "rows": [[_cell(v) for v in r] for r in rows[:ROW_CAP]], "truncated": trunc}


def _cell(v):
    if v is None or isinstance(v, (int, float, bool, str)):
        return v
    return str(v)[:300]


def sweep_identifier(value: str) -> dict:
    """Case-insensitive substring search of value in every text column of every sandbox table."""
    value = (value or "").strip()
    if len(value) < 3:
        return {"error": "value too short", "matches": []}
    matches = []
    with _reader() as c:
        c.read_only = True
        for t, cols in tables().items():
            if not any(col == "id" for col, _ in cols):
                continue
            for col, typ in cols:
                if typ not in TEXT_TYPES:
                    continue
                q = sql.SQL("SELECT id, left({col}, 160) FROM sandbox.{t} WHERE {col} ILIKE %s LIMIT 100").format(
                    col=sql.Identifier(col), t=sql.Identifier(t))
                for pk, snip in c.execute(q, (_like(value),)).fetchall():
                    matches.append({"locator": f"pg:sandbox.{t}:{pk}", "column": col, "snippet": snip})
        c.rollback()
    matches += files.grep(value)["matches"]
    return {"count": len(matches), "matches": matches}


def phone_pattern(phone: str) -> str | None:
    """POSIX regex for the last 7 digits of a phone in any common format (555-0100, (555) 0100, 555.0100,
    5550100), not part of a longer digit run. None if the number has fewer than 7 digits."""
    d = re.sub(r"\D", "", phone or "")[-7:]
    if len(d) < 7:
        return None
    return rf"(^|[^0-9]){d[:3]}[-. )(]{{0,2}}{d[3:]}([^0-9]|$)"


def sweep_regex(pattern: str) -> dict:
    """Regex search (POSIX, case-insensitive) in every text column of every sandbox table and in the export files."""
    matches = []
    with _reader() as c:
        c.read_only = True
        for t, cols in tables().items():
            for col, typ in cols:
                if typ not in TEXT_TYPES or col == "id":
                    continue
                q = sql.SQL("SELECT id, left({col}, 160) FROM sandbox.{t} WHERE {col} ~* %s LIMIT 100").format(
                    col=sql.Identifier(col), t=sql.Identifier(t))
                for pk, snip in c.execute(q, (pattern,)).fetchall():
                    matches.append({"locator": f"pg:sandbox.{t}:{pk}", "column": col, "snippet": snip})
        c.rollback()
    rx = re.compile(pattern.replace("[^0-9]", r"\D"), re.I)
    for f in files.list_files()["files"]:
        for n, line in enumerate(files._lines(files.safe_path(f["path"])), 1):
            if rx.search(line):
                matches.append({"locator": f"file:{f['path']}:{n}", "column": "line", "snippet": line.rstrip("\r")[:160]})
    return {"count": len(matches), "matches": matches}


PHONE_TOKEN = re.compile(r"\+?[0-9][0-9 ().-]{5,}[0-9]")


def phone_in(text: str, phone: str) -> bool:
    """True if text holds this phone number: some phone-like run of digits whose digits are a suffix of the
    phone's digits, at least 7 long. '(212) 555-0100' is not '+1 555 0100'; '555-0100' and '1-555-0100' are."""
    want = re.sub(r"\D", "", phone or "")
    for m in PHONE_TOKEN.finditer(text or ""):
        got = re.sub(r"\D", "", m.group())
        if len(got) >= 7 and want.endswith(got):
            return True
    return False


def sweep_phone(phone: str) -> dict:
    """The phone in any common format: a regex pass in SQL, then an exact digit check on each full value."""
    pat = phone_pattern(phone)
    if not pat:
        return {"count": 0, "matches": []}
    out = []
    for m in sweep_regex(pat)["matches"]:
        if m["locator"].startswith("file:"):
            full = files.read_line(m["locator"]) or ""
        else:
            row = fetch_row(m["locator"]) or {}
            full = str(row.get(m["column"], ""))
        if phone_in(full, phone):
            out.append(m)
    return {"count": len(out), "matches": out}


def vector_search(embedding: list[float], k: int = 5) -> dict:
    vec = "[" + ",".join(f"{x:.6f}" for x in embedding) + "]"
    with _reader() as c:
        c.read_only = True
        rows = c.execute(
            """SELECT id, source_ticket_id, left(content, 200), 1 - (embedding <=> %s::vector) AS sim
               FROM sandbox.doc_chunks ORDER BY embedding <=> %s::vector LIMIT %s""", (vec, vec, max(1, min(k, 20)))).fetchall()
        c.rollback()
    return {"results": [{"locator": f"pg:sandbox.doc_chunks:{i}", "source_ticket_id": s, "content": t,
                         "similarity": round(float(sim), 4)} for i, s, t, sim in rows]}


def query(q: str, params=()) -> list[tuple]:
    """Deterministic read helper for the rule-based stages (still ork_reader, read-only)."""
    with _reader() as c:
        c.read_only = True
        rows = c.execute(q, params).fetchall()
        c.rollback()
    return rows


def fetch_row(locator: str) -> dict | None:
    if locator.startswith("file:"):
        line = files.read_line(locator)
        return None if line is None else {"line": line}
    m = re.fullmatch(r"pg:sandbox\.([a-z_]+):(\d+)", locator)
    if not m or m.group(1) not in tables():
        return None
    with _reader() as c:
        c.row_factory = psycopg.rows.dict_row
        cols = [col for col, typ in tables()[m.group(1)] if typ != "USER-DEFINED"]
        r = c.execute(sql.SQL("SELECT {} FROM sandbox.{} WHERE id = %s").format(
            sql.SQL(", ").join(map(sql.Identifier, cols)), sql.Identifier(m.group(1))), (int(m.group(2)),)).fetchone()
    return r


def decls() -> list[dict]:
    s = lambda **p: {"type": "OBJECT", "properties": {k: {"type": v} for k, v in p.items()}, "required": list(p)}  # noqa: E731
    return [
        {"name": "list_tables", "description": "List sandbox tables and column names.", "parameters": {"type": "OBJECT", "properties": {}}},
        {"name": "describe_table", "description": "Columns, types, foreign keys and row count of a sandbox table.", "parameters": s(table="STRING")},
        {"name": "run_select", "description": "Run one read-only SELECT/WITH statement on schema sandbox (5 s timeout, max 200 rows).", "parameters": s(sql="STRING")},
        {"name": "sweep_identifier", "description": "Case-insensitive search for a value in every text column of every sandbox table.", "parameters": s(value="STRING")},
        {"name": "vector_search", "description": "Semantic search over doc_chunks; returns the top k chunks with cosine similarity.", "parameters": s(query="STRING", k="INTEGER")},
        {"name": "list_files", "description": "List the export files (CSV exports, logs) that may hold the subject's data.", "parameters": {"type": "OBJECT", "properties": {}}},
        {"name": "grep_files", "description": "Case-insensitive literal search in the export files. Optional path limits it to one file. Returns file:<path>:<line> locators.",
         "parameters": {"type": "OBJECT", "properties": {"pattern": {"type": "STRING"}, "path": {"type": "STRING"}}, "required": ["pattern"]}},
        {"name": "record_hit", "description": "Record a row or file line that holds the data subject's data. Locator format pg:sandbox.<table>:<id> or file:<path>:<line>.",
         "parameters": s(locator="STRING", matched_value="STRING", how_found="STRING")},
    ]
