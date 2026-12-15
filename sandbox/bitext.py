"""Bitext customer-support text (public third-party data) used for background support tickets.

Dataset: bitext/Bitext-customer-support-llm-chatbot-training-dataset on Hugging Face, license CDLA-Sharing-1.0.
Downloaded at generation time into var/datasets/ (not committed), pinned to one revision and checked
against the sha256 recorded below. A failed download or a checksum mismatch raises BitextError;
there is no fallback to other text.
"""
import csv
import hashlib
import os
import re
import urllib.request
from functools import lru_cache
from pathlib import Path

REPO = "bitext/Bitext-customer-support-llm-chatbot-training-dataset"
REVISION = "430d1a89bd93bd1fa23c16f29dd53e73f0087443"
FILENAME = "Bitext_Sample_Customer_Support_Training_Dataset_27K_responses-v11.csv"
SHA256 = "6f81102b0100b97b8468eb04368033a23206bf1fde9d53500d5806ec1001a434"
EXPECTED_ROWS = 26872
URL = f"https://huggingface.co/datasets/{REPO}/resolve/{REVISION}/{FILENAME}"
LICENSE = "CDLA-Sharing-1.0"
DATA_DIR = Path(__file__).resolve().parent.parent / "var" / "datasets"
PLACEHOLDER = re.compile(r"\{\{([^{}]+)\}\}")


class BitextError(RuntimeError):
    pass


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def ensure_dataset(data_dir=None):
    """Return the path of the pinned CSV, downloading it first if needed. Raises BitextError."""
    data_dir = Path(data_dir or DATA_DIR)
    path = data_dir / REVISION / FILENAME
    if path.exists():
        if _sha256_file(path) == SHA256:
            return path
        raise BitextError(f"{path} exists but its sha256 does not match the pinned value {SHA256}; delete it and retry")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": "dataset-fetch/1.0"})
        with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as out:
            while block := resp.read(1 << 20):
                out.write(block)
    except Exception as e:  # noqa: BLE001
        tmp.unlink(missing_ok=True)
        raise BitextError(f"could not download the Bitext dataset from {URL}: {type(e).__name__}: {e}") from e
    got = _sha256_file(tmp)
    if got != SHA256:
        tmp.unlink(missing_ok=True)
        raise BitextError(f"Bitext download checksum mismatch: expected {SHA256}, got {got}")
    os.replace(tmp, path)
    return path


@lru_cache(maxsize=1)
def load_rows():
    """Customer messages ('instruction' column) usable as ticket bodies, as a list of (text, intent)."""
    path = ensure_dataset()
    with open(path, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if len(rows) != EXPECTED_ROWS:
        raise BitextError(f"Bitext row count {len(rows)} != pinned {EXPECTED_ROWS}")
    usable = []
    for r in rows:
        t = " ".join(r["instruction"].split())
        if 25 <= len(t) <= 220:
            usable.append((t, r["intent"]))
    return {"total_rows": len(rows), "usable": usable}


def info():
    d = load_rows()
    return {"repo": REPO, "revision": REVISION, "file": FILENAME, "sha256": SHA256, "license": LICENSE,
            "rows_total": d["total_rows"], "rows_usable": len(d["usable"])}


def fill(text, values):
    """Replace every {{Placeholder}} using values(name) -> str. Unknown names are an error, never left in."""
    return PLACEHOLDER.sub(lambda m: values(m.group(1).strip()), text)
