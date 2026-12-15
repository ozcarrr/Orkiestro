"""Verify a signed Orkiestro report against a trusted public key.

    python -m orkiestro.verify report.json --server https://orkiestro.onrender.com
    python -m orkiestro.verify report.json --public-key <base64>

The key embedded in a report is not trusted on its own (anyone can sign a forged report with their own key), so one
of --server or --public-key is required."""
import argparse
import json
import sys

import httpx

from .signing import verify


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="orkiestro.verify")
    ap.add_argument("report")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--public-key", help="trusted base64 raw Ed25519 public key")
    g.add_argument("--server", help="Orkiestro base URL; its /api/public-key is the trusted key")
    a = ap.parse_args(argv)
    with open(a.report) as f:
        report = json.load(f)
    report = report.get("report", report) if "signature" not in report else report   # accept a full run view
    key = a.public_key or httpx.get(a.server.rstrip("/") + "/api/public-key", timeout=30).json()["public_key"]
    ok = verify(report, key)
    print("valid" if ok else "INVALID (bad signature, or not signed by the trusted key)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
