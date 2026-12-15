"""Export files: confined reads (discovery) and in-place line redaction (executor).
Everything lives under $ORK_VAR_DIR/exports. Locator: file:<relative path>:<1-based line>."""
import csv
import io
import os
import re
import tempfile
from pathlib import Path

from . import config

MARKER = "[redacted by orkiestro]"
MAX_BYTES = 5_000_000
LOC = re.compile(r"file:([^:]+):(\d+)")


def root() -> Path:
    return (config.var_dir() / "exports").resolve()


def safe_path(rel: str) -> Path:
    """Resolve rel inside the exports directory or raise ValueError (absolute, '..', symlink escape)."""
    rel = str(rel or "")
    if not rel or "\x00" in rel or rel.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", rel) or ".." in re.split(r"[\\/]", rel):
        raise ValueError(f"path not allowed: {rel[:80]!r}")
    p = (root() / rel).resolve()
    if not p.is_relative_to(root()) or not p.is_file():
        raise ValueError(f"path not allowed or not a file: {rel[:80]!r}")
    if p.stat().st_size > MAX_BYTES:
        raise ValueError("file too large")
    return p


def _lines(p: Path) -> list[str]:
    return p.read_bytes().decode("utf-8", "replace").split("\n")


def list_files() -> dict:
    out = []
    for p in sorted(root().rglob("*")):
        try:
            rel = p.relative_to(root()).as_posix()
            q = safe_path(rel)
        except ValueError:
            continue
        out.append({"path": rel, "lines": len(_lines(q)), "is_csv": q.suffix.lower() == ".csv"})
    return {"files": out}


def grep(value: str, path: str | None = None, cap: int = 100) -> dict:
    """Case-insensitive literal substring search. Optional path restricts to one file (validated)."""
    value = (value or "").strip()
    if len(value) < 3:
        return {"error": "value too short", "matches": [], "count": 0}
    try:
        rels = [path] if path else [f["path"] for f in list_files()["files"]]
        for r in rels:
            safe_path(r)
    except ValueError as e:
        return {"error": str(e), "matches": [], "count": 0}
    needle, matches = value.lower(), []
    for rel in rels:
        for n, line in enumerate(_lines(safe_path(rel)), 1):
            if needle in line.lower():
                matches.append({"locator": f"file:{rel}:{n}", "column": "line", "snippet": line.rstrip("\r")[:160]})
    return {"count": len(matches), "matches": matches[:cap]}


def read_line(locator: str) -> str | None:
    m = LOC.fullmatch(locator)
    if not m:
        return None
    try:
        lines = _lines(safe_path(m.group(1)))
    except ValueError:
        return None
    n = int(m.group(2))
    return lines[n - 1].rstrip("\r") if 1 <= n <= len(lines) else None


def redact_line(locator: str) -> str:
    """Replace one line in place (atomic, line numbers stay stable). Returns 'redacted' or 'already_redacted'."""
    m = LOC.fullmatch(locator)
    if not m:
        raise ValueError("bad file locator")
    p, n = safe_path(m.group(1)), int(m.group(2))
    lines = _lines(p)
    if not 1 <= n <= len(lines):
        raise ValueError("line out of range")
    old = lines[n - 1]
    cr = "\r" if old.endswith("\r") else ""
    body = old.rstrip("\r")
    if p.suffix.lower() == ".csv":
        if n == 1:
            raise ValueError("csv header line is never redacted")
        nfields = len(next(csv.reader(io.StringIO(body)), [""]))
        new = "," * (nfields - 1)
        if set(body) <= {","}:
            return "already_redacted"
    else:
        new = MARKER
        if body == MARKER:
            return "already_redacted"
    lines[n - 1] = new + cr
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".ork-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write("\n".join(lines).encode("utf-8"))
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, p.stat().st_mode & 0o777)
        os.replace(tmp, p)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return "redacted"
