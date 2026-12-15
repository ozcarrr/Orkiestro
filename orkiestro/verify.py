"""Verify a signed Orkiestro report: python -m orkiestro.verify report.json [--public-key B64]"""
import argparse
import json
import sys

from .signing import verify


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="orkiestro.verify")
    ap.add_argument("report")
    ap.add_argument("--public-key", default=None, help="base64 raw Ed25519 public key (default: the key embedded in the report)")
    a = ap.parse_args(argv)
    with open(a.report) as f:
        report = json.load(f)
    report = report.get("report", report) if "signature" not in report else report   # accept a full run view
    ok = verify(report, a.public_key)
    print("valid" if ok else "INVALID")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
