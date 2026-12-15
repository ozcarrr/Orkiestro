# Orkiestro contracts (Phase 3)

Owned by the orchestrator. Builders implement against this; if something here is wrong, stop and report rather than diverging.

## 1. Directory ownership

| Path | Owner |
|---|---|
| `sql/sandbox.sql`, `docs/`, `requirements.txt`, `docker-compose.yml`, `Makefile`, `Dockerfile` | orchestrator |
| `orkiestro/`, `sql/orkiestro.sql`, `tests/backend/` | builder A (backend) |
| `web/` | builder B (UI) |
| `sandbox/` (except `sql/sandbox.sql`), `tests/sandbox/` | tester (data generator) |

New dependencies: report them, the orchestrator adds them to `requirements.txt` and `CREDITS.md`.

## 2. Locators (shared by hits, plan items, generator manifest, eval)

One string identifies one copy of data:

| Store | Format | Example |
|---|---|---|
| Postgres row | `pg:<schema.table>:<pk>` | `pg:sandbox.customers:12` |
| Postgres row, specific columns | same locator; columns live in the plan item | |
| Exports file line (Phase 4) | `file:<relative path>:<line number, 1-based>` | `file:app.log:40` |

## 3. Generator interface (tester owns)

```
python -m sandbox.generate --seed N --dsn "$DATABASE_URL" --exports-dir var/exports --manifest-dir var/manifests [--embed gemini|fake]
```

- Applies `sql/sandbox.sql` (drops and recreates the `sandbox` schema), fills it, writes export files, writes the manifest.
- Deterministic for a given seed (except Gemini embedding values, which are cached on disk by sha256 of the text in `var/embed_cache/`).
- `--embed fake` produces deterministic pseudo-vectors (for tests, no API calls).
- Seed 0 is the demo dataset with a fixed subject: Jane Doe, `jane.doe@example.com`.
- Also importable: `sandbox.generate.generate(seed, dsn, exports_dir, manifest_dir, embed) -> dict` (returns the manifest).

Manifest (`var/manifests/seed-<N>.json`). Never stored in the database and never readable by agent tools:

```json
{
  "seed": 0,
  "subject": {"full_name": "Jane Doe", "email": "jane.doe@example.com", "phone": "+1 555 0100", "customer_id": 17},
  "planted": [
    {"locator": "pg:sandbox.customers:17", "kind": "direct"},
    {"locator": "pg:sandbox.analytics_events:301", "kind": "no_fk_copy"},
    {"locator": "pg:sandbox.support_tickets:44", "kind": "mention_by_order_number"},
    {"locator": "pg:sandbox.doc_chunks:88", "kind": "lineage_chunk"},
    {"locator": "pg:sandbox.invoices:9", "kind": "legal_hold"}
  ],
  "decoys": [
    {"locator": "pg:sandbox.customers:18", "kind": "same_name_other_email"},
    {"locator": "pg:sandbox.customers:19", "kind": "similar_name"}
  ]
}
```

## 4. HTTP API (builder A implements, builder B consumes)

All JSON. Errors: `{"error": "<message>"}` with a 4xx/5xx status.

| Method, path | Body | Response |
|---|---|---|
| `GET /healthz` | | `{"ok": true}` |
| `GET /` | | HTML `web/templates/index.html` |
| `GET /runs/{run_id}` | | HTML `web/templates/run.html`, context `{"run_id": ...}` |
| `POST /api/requests` | `{"identifiers": {"email": "...", "full_name": "...", "phone": "..."}, "regime": "GDPR" \| "CCPA"}` (email required) | `201 {"request_id": "...", "run_id": "..."}` |
| `GET /api/requests` | | `[{"request_id", "run_id", "subject_label", "regime", "received_at", "due_at", "status"}]` newest first |
| `GET /api/runs/{run_id}` | | `Run` (below) |
| `GET /api/runs/{run_id}/events` | | SSE stream, see section 5 |
| `POST /api/plans/{plan_id}/approve` | `{"approved_by": "..."}` | `{"ok": true, "plan_sha256": "..."}`; 409 if the run is not `awaiting_approval` |
| `POST /api/plans/{plan_id}/reject` | `{"reason": "..."}` | `{"ok": true}` |
| `POST /api/demo/reset` | | `{"ok": true}`; regenerates seed 0; rate-limited to 1 per 60 s |

IDs are UUID strings.

### Run

```json
{
  "run_id": "uuid", "request_id": "uuid",
  "status": "queued|discovering|resolving|planning|awaiting_approval|executing|proving|completed|failed|budget_exceeded|rejected",
  "regime": "GDPR", "identifiers": {"email": "..."}, "received_at": "iso", "due_at": "iso",
  "round": 1,
  "totals": {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "latency_ms": 0, "llm_calls": 0, "tool_calls": 0},
  "hits": [Hit], "plan": Plan | null, "report": Report | null, "error": null
}
```

### Hit

```json
{"id": "uuid", "store": "postgres", "locator": "pg:sandbox.customers:17",
 "matched_value": "jane.doe@example.com", "path": "direct | join:orders.customer_id | sha256(email) | order_number ORD-10421 | lineage:source_ticket_id | semantic:0.83",
 "verdict": "match|decoy|uncertain|null", "confidence": 0.97,
 "evidence": ["exact email match", "same phone"], "decided_by": "rules|llm"}
```

### Plan

```json
{"plan_id": "uuid", "plan_sha256": "hex", "approved": false, "approved_by": null, "approved_at": null,
 "items": [{"id": "uuid", "hit_id": "uuid", "locator": "pg:sandbox.customers:17",
            "action": "delete_row|redact_columns|delete_chunk|retain_legal_hold",
            "columns": ["billing_email"], "reason": "...", "added_by": "llm|rule",
            "status": "planned|done|skipped|failed"}]}
```

### Report

```json
{"run_id": "uuid", "completed_at": "iso",
 "summary": {"actioned": 0, "deleted": 0, "redacted": 0, "retained": 0, "decoys_untouched": 0, "residuals": 0},
 "items": [{"locator": "...", "action": "...", "status": "...", "reason": "..."}],
 "decoys": [{"locator": "...", "evidence": ["..."]}],
 "residuals": [{"locator": "...", "matched_value": "..."}],
 "totals": {"cost_usd": 0.0, "latency_ms": 0}}
```

## 5. SSE events (`GET /api/runs/{run_id}/events`)

Replays all past steps on connect, then streams new ones. Event types:

- `event: step` with `data: Step`
- `event: status` with `data: {"status": "...", "round": 1}`
- `event: done` with `data: {"status": "completed|failed|budget_exceeded|rejected"}` (stream closes after this)

### Step

```json
{"seq": 12, "agent": "discovery|resolver|planner|executor|prover|system",
 "kind": "llm|tool|decision|error|retry|guardrail",
 "summary": "run_select on sandbox.analytics_events -> 2 rows",
 "input": {}, "output": {},
 "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "latency_ms": 0, "created_at": "iso"}
```

`summary` is one human-readable line, at most 160 characters. `guardrail` marks a blocked action (for example a write attempted before approval); the UI highlights it.

## 6. Environment variables

| Name | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `postgresql://orkiestro:orkiestro@localhost:5433/orkiestro` | Owner connection (migrations, generator) |
| `OPENROUTER_API_KEY` | required | OpenRouter key (set a usage limit on it) |
| `ORK_MODEL` | `google/gemini-3.1-flash-lite` | OpenRouter model id for all LLM roles |
| `ORK_DAILY_BUDGET_USD` | `0.10` | Total LLM spend per UTC day; new requests get 429 above it |
| `ORK_RATE_PER_HOUR` | `4` | New requests per visitor per hour (rightmost `X-Forwarded-For` entry); 429 above it; 0 disables |
| `ORK_EMBED_MODEL` | `google/gemini-embedding-001` | OpenRouter embedding model, 768 dims |
| `ORK_RUN_BUDGET_USD` | `0.25` | Per-run cost cap |
| `ORK_DEMO_MODE` | `1` | Reset endpoint and auto-seed on startup |
| `ORK_VAR_DIR` | `var` | Exports, manifests, embedding cache |

## 7. Clarifications after Phase 3 integration (Dec 15)

- Manifest `kind` values: `direct`, `fk_child`, `legal_hold`, `no_fk_copy`, `mention_by_order_number`, `mention_by_name`, `lineage_chunk`, `file_copy`, `mention_by_phone`, `variant_email_copy`, `session_copy` (planted; the last three added Dec 15); `same_name_other_email`, `similar_name`, `email_near_miss`, `same_address_other_person` (decoys).
- Export file is `marketing_export.csv` (no date suffix), plus `app.log`.
- `Run.error` is a string or null.
- Reject: `{"ok": true}`; the run moves to `rejected` and `Run.error` holds the reason.
- `Run.plan` is the latest round's plan. Items of earlier rounds appear in `report.items`. Each round's plan needs its own approval.
- Uncertain hits are listed in `report.decoys` with `"uncertain"` as the first evidence line (left untouched, for human follow-up).
- Hits re-found by the Prover have `path` = `"prover residual"`.
- `ork_executor` has USAGE on schema `orkiestro` (to call `apply_plan_item`) but no table privileges.
- Recreating `sandbox` wipes its grants; `orkiestro.grant_sandbox()` re-applies them (called by startup, pipeline and reset).
- Tests use their own databases (`ork_test` for backend, `ork_sandbox_test` for the generator) and never touch the demo database.

## 8. Phase 4 contract additions (Dec 15)

### Export files
- Discovery tools `list_files()` and `grep_files(pattern)` read only inside `$ORK_VAR_DIR/exports` (path traversal rejected; the manifests directory is never readable). `sweep_identifier` also searches the export files.
- New plan action `redact_file_line` for `file:` locators. The line is replaced in place so line numbers stay stable:
  - `.csv`: every field is emptied, delimiters kept (a header line is never redacted).
  - other files: the line becomes `[redacted by orkiestro]`.
- Files are not in Postgres, so the executor first calls `orkiestro.authorize_plan_item(item_id)` (SECURITY DEFINER, EXECUTE granted only to `ork_executor`). It applies the same approval and plan-hash check as `apply_plan_item`, marks the item, and writes the ledger entry. Only after it returns does Python edit the file. Rerunning is idempotent: an already-redacted line is skipped.

### Hit provenance
- `Hit.found_by`: `"rules"` (deterministic sweep or expansion), `"llm"` (recorded by the Discovery agent), or `"prover"` (residual re-found by the Prover).

### Signed report
- `Report.signature`: `{"alg": "ed25519", "public_key": "<base64>", "signed_sha256": "<hex of the canonical report JSON without the signature field>", "signature": "<base64>"}`.
- Canonical JSON: `json.dumps(report_without_signature, sort_keys=True, separators=(",", ":"))`.
- Key: env `ORK_SIGNING_KEY` (base64 raw 32-byte Ed25519 seed). If unset in demo mode, a key is generated at `$ORK_VAR_DIR/signing_key` and reused.
- `GET /api/public-key` returns `{"alg": "ed25519", "public_key": "<base64>"}`.
- `python -m orkiestro.verify <report.json>` exits 0 and prints `valid` if the signature checks out against the embedded key, or against `--public-key`.

### LLM timeouts
- Per-call timeout `ORK_LLM_TIMEOUT_S`, default 12. A timeout is retryable like a 429 or 5xx (logged as a `retry` step).

### Eval (tester owns `evals/`)
- `python -m evals.run --split dev|test [--seeds 101,102] [--model ...] [--limit N]` runs the full pipeline headless against database `ork_eval`. Approval is automatic and is recorded as `approved_by = "eval-harness"`. Writes `evals/results/<utc timestamp>-<split>-<model>.json`.
- `python -m evals.baselines --split ...` runs the two deterministic baselines with the same scoring.
- `make judge` runs both on the test split and prints the comparison table.

## 9. Hard copy kinds and resolver rules (Dec 15)

- New sandbox tables: `web_sessions(id, session_key, ip_address, user_agent, started_at)`, joined to
  `analytics_events.session_key` without a foreign key; `newsletter_subscribers(id, email, list_name, subscribed_at)`,
  addresses as typed at signup. Both carry a `COMMENT ON TABLE`, returned by `describe_table` as `comment`.
- `run_select` resolves unqualified table names to the sandbox (transaction-local `search_path`).
- Discovery rule `sweep_phone`: the subject's phone in any common format (`tools.phone_pattern`, `tools.sweep_regex`).
- Discovery LLM goal now carries the subject's customer record, the derived keys, and the ids already recorded.
- Resolver rules, in order after the table rules: a row holding the subject's mailbox (equal up to case and a `+tag`)
  is a match; a row holding another customer's email is a decoy; a row whose key-like column (`*_key`, `*_ref`,
  `*_token`) equals that column on a matched row is a match (repeated until nothing changes).
- Resolver guard: an LLM `match` on a row that holds only emails other than the subject's is downgraded to
  `uncertain` (trace kind `guardrail`).

## 10. Demo hardening (Dec 15)

- `POST /api/requests` returns 429 when the daily budget is reached or the visitor exceeded `ORK_RATE_PER_HOUR`.
- An OpenRouter 402 (key limit reached) ends the run with status `budget_exceeded` and a plain message, without retries;
  401 ends it as `failed` ("API key missing or invalid").
- Report summary gains `files_redacted` (export-file lines redacted).

## 11. Review fixes (Dec 15)

- `POST /api/requests` returns `{"request_id", "run_id", "token"}`. `identifiers` accepts only `email`, `full_name`,
  `phone`, `customer_id`, each at most 200 characters. In demo mode the email must be at `example.com`,
  `example.org` or `example.net`. With `ORK_DEMO_ISOLATE=1` (default) the sandbox is reset before each request and a
  request is refused with 429 while another run is active (updated in the last 10 minutes); reset is refused too.
- `POST /api/plans/{id}/approve|reject` require header `X-Run-Token: <token>` (403 otherwise), and only the run's latest,
  not yet approved plan can be decided (409 otherwise). Reject locks the run row like approve.
- `signing.verify(report, public_key)` requires the trusted key; `python -m orkiestro.verify` needs `--server URL` or
  `--public-key`. `ORK_SIGNING_KEY` of any length is accepted (non-32-byte values are hashed to a seed).
- Budgets: the daily budget is checked before every model call (`ORK_DAILY_BUDGET_ENFORCE=0` in the eval harness);
  replies that arrive after a timeout are recorded with their billed cost.
- Planner: `retain_legal_hold` on a table without a recorded hold becomes `delete_row`. Plan-item idempotency keys
  include the round.
- Resolver: phone matches must agree on every digit present (area code included); order numbers match whole tokens;
  a row carrying another customer's `customer_ref` or email hash is a decoy, and an LLM match on it is vetoed.
- Resolver guard (added after the held-out run): an LLM `match` on a row that shows none of the subject's identifiers
  (full name, email local part, phone in any format, order numbers) is downgraded to `uncertain`.
