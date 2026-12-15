"""Headless browser check against web/dev_mock.py. Needs Chromium (not a pytest test).

Run: .venv/bin/python web/browser_check.py
"""
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "var" / "screenshots"
BASE = "http://127.0.0.1:8001"

TRICKY = {"b": [1.0, 1e-05, 0.013281, 1e16, 0.0, -2, 123456789012345678901], "a": {"z": "café \U0001f600 \x01\x7f\"\\\n", "é": None, "A": True},
          "empty": {}, "list": []}


def wait_up():
    for _ in range(50):
        try:
            urllib.request.urlopen(BASE + "/healthz", timeout=1)
            return
        except Exception:
            time.sleep(0.2)
    raise SystemExit("dev_mock did not start")


def main():
    SHOTS.mkdir(parents=True, exist_ok=True)
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "web.dev_mock:app", "--port", "8001", "--log-level", "warning"], cwd=ROOT)
    errors = []
    try:
        wait_up()
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": 1280, "height": 720})
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))

            page.goto(BASE + "/")
            page.wait_for_selector("#req-table tbody tr")
            page.screenshot(path=str(SHOTS / "index.png"))
            page.fill("input[name=email]", "jane.doe@example.com")
            page.fill("input[name=full_name]", "Jane Doe")
            page.click("#new-form button[type=submit]")
            page.wait_for_url("**/runs/*")

            page.wait_for_function("document.getElementById('h-status').textContent === 'awaiting_approval'", timeout=60000)
            page.wait_for_selector("#plan button.primary")
            assert "VETOED" in page.inner_text("#trace") and "BLOCKED" in page.inner_text("#trace")
            hits = page.inner_text("#hits")
            assert "found by deterministic sweeps" in hits and "Export files" in hits and "file:app.log:40" in hits
            assert "app.log line 40" in page.inner_text("#plan")
            page.evaluate("document.getElementById('trace').scrollTop = 1e6")
            page.screenshot(path=str(SHOTS / "run-awaiting.png"))

            page.fill("#plan input", "dpo@example.com")
            page.click("#plan button.primary")
            page.wait_for_function("document.getElementById('h-status').textContent === 'completed'", timeout=60000)
            page.wait_for_selector("#verify-btn")
            assert "ed25519" in page.inner_text("#report")
            page.click("#verify-btn")
            page.wait_for_function("document.getElementById('sig-result').textContent.length > 12", timeout=10000)
            result = page.inner_text("#sig-result")
            assert result.startswith("Signature valid"), result
            fp = page.inner_text(".sigpanel")
            assert "public key sha256" in fp.lower() and len(fp.split("\n")[2].split()[-1]) == 16, fp
            page.locator("#report-card").scroll_into_view_if_needed()
            page.evaluate("document.getElementById('verify-btn').scrollIntoView({block: 'center'})")
            page.screenshot(path=str(SHOTS / "run-completed.png"))

            # canonicalization must match Python byte for byte
            expect = json.dumps(TRICKY, sort_keys=True, separators=(",", ":"))
            got = page.evaluate("t => Orkiestro._canon(Orkiestro._parseRaw(t))", json.dumps(TRICKY))
            assert got == expect, (got, expect)
            b.close()
        assert not errors, errors
        print("browser check OK: Signature valid, no console errors, canonical JSON matches Python")
    finally:
        srv.terminate()
        srv.wait(5)


if __name__ == "__main__":
    main()
