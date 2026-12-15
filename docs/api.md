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
| `GEMINI_API_KEY` | required | Google AI Studio key |
| `ORK_MODEL` | `gemini-3.1-flash-lite` | Model for all LLM roles |
| `ORK_EMBED_MODEL` | `gemini-embedding-001` | Embedding model, 768 dims |
| `ORK_RUN_BUDGET_USD` | `0.25` | Per-run cost cap |
| `ORK_DEMO_MODE` | `1` | Reset endpoint and auto-seed on startup |
| `ORK_VAR_DIR` | `var` | Exports, manifests, embedding cache |

## 7. Clarifications after Phase 3 integration (Dec 15)

- Manifest `kind` values: `direct`, `fk_child`, `legal_hold`, `no_fk_copy`, `mention_by_order_number`, `mention_by_name`, `lineage_chunk`, `file_copy` (planted); `same_name_other_email`, `similar_name`, `email_near_miss`, `same_address_other_person` (decoys).
- Export file is `marketing_export.csv` (no date suffix), plus `app.log`.
- `Run.error` is a string or null.
- Reject: `{"ok": true}`; the run moves to `rejected` and `Run.error` holds the reason.
- `Run.plan` is the latest round's plan. Items of earlier rounds appear in `report.items`. Each round's plan needs its own approval.
- Uncertain hits are listed in `report.decoys` with `"uncertain"` as the first evidence line (left untouched, for human follow-up).
- Hits re-found by the Prover have `path` = `"prover residual"`.
- `ork_executor` has USAGE on schema `orkiestro` (to call `apply_plan_item`) but no table privileges.
- Recreating `sandbox` wipes its grants; `orkiestro.grant_sandbox()` re-applies them (called by startup, pipeline and reset).
- Tests use their own databases (`ork_test` for backend, `ork_sandbox_test` for the generator) and never touch the demo database.
