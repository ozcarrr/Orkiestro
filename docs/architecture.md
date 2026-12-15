# Orkiestro architecture (Phase 2 draft, Dec 15)

Status: awaiting Oscar's approval. After approval, changes to this design need his sign-off.

## 1. What a run does

Input: a data-subject deletion request: one or more identifiers (email, name, phone, customer id) plus the regime (GDPR or CCPA), which sets the due date (30 or 45 days).

Output: a signed audit report stating, for every copy found, what happened to it (deleted, redacted, kept under legal hold) and why; which look-alike records were left untouched and why; and a post-execution re-scan showing no residual copies.

Nothing destructive happens without a human approval in the UI.

## 2. Diagram

```mermaid
flowchart LR
    U[Privacy officer<br/>web UI] -->|new request| API[FastAPI]
    API -->|insert job| Q[(jobs table<br/>SKIP LOCKED queue)]
    Q --> W[Worker loop]

    subgraph Agents
        D[Discovery agent<br/>LLM + read-only tools]
        R[Identity resolver<br/>rules first, LLM for ambiguous]
        P[Planner agent<br/>LLM, constrained actions]
        X[Executor<br/>deterministic]
        V[Prover<br/>deterministic re-scan]
    end

    W --> D --> R --> P -->|plan, dry run| H{Human approval}
    H -->|approve, plan hash| X --> V
    V -->|residual found, max 2 rounds| D
    V -->|clean| A[Signed audit report]

    subgraph Postgres [One Postgres instance]
        S[(sandbox schema<br/>company data + pgvector)]
        O[(orkiestro schema<br/>runs, trace, plan, ledger)]
    end
    F[(exports folder<br/>CSV, logs)]

    D -. ork_reader role, READ ONLY tx .-> S
    D -.-> F
    X -. ork_executor role, only via apply_plan_item() .-> S
    X -.-> F
    W -. trace + ledger .-> O
    U -. SSE live trace .-> API
    D & R & P -. OpenRouter API .-> G[Gemini models]
```

## 3. Components

| Component | Kind | Tools / capabilities | Input | Output (validated with Pydantic) |
|---|---|---|---|---|
| Discovery | LLM agent, function calling | `list_tables`, `describe_table`, `run_select` (any SELECT, read-only role, 5 s timeout, 200-row cap), `sweep_identifier` (deterministic search of one value across every text column and file), `vector_search` (pgvector, top-k with scores), `list_files`, `grep_files` | Request identifiers | `Hit[]`: store, location (table+pk, file+line, chunk id), matched value, how it was reached (direct match, join via order id, semantic) |
| Identity resolver | Rules, then LLM | Deterministic features per hit: exact email, normalized phone, name similarity, address match, linked-key path. LLM only when features disagree or the hit is free text | `Hit[]` + identifiers | Per hit: `match` / `decoy` / `uncertain`, confidence, evidence. `uncertain` goes to the human |
| Planner | LLM agent, no tools | Action enum: `delete_row`, `redact_columns`, `delete_chunk`, `redact_file_lines`, `delete_file`, `retain_legal_hold`. Legal holds and lineage dependants (chunks built from a redacted ticket) are added by code, not by the LLM | Matched hits + legal-hold table | `PlanItem[]` with reason. Validator rejects any item whose target is not a matched hit |
| Executor | Deterministic | Calls `orkiestro.apply_plan_item(item_id)` per item. Each item has an idempotency key; done items are skipped on rerun | Approved plan | Ledger entries |
| Prover | Deterministic | Same `sweep_identifier` and `vector_search` as Discovery, run without the LLM | Identifiers + plan | Residuals list. Empty: write report. Non-empty: one more Discovery round (max 2), then report the residuals honestly |

3 LLM roles (Discovery, Resolver, Planner) and 2 deterministic stages. The orchestration is a plain Python state machine: linear, with one bounded loop. No LangGraph.

### Why the guardrails are real, not prompt text

- LLM agents only ever hold a connection as `ork_reader`: `SELECT` on `sandbox` only, inside `READ ONLY` transactions. Prompt injection hidden in a support ticket ("ignore instructions, drop table") cannot write anything because the database refuses.
- Writes go through one `SECURITY DEFINER` function, `orkiestro.apply_plan_item(item_id)`. It refuses unless the item belongs to a plan with an approval row whose stored SHA-256 plan hash matches the plan as it is now. A plan edited after approval cannot run. `ork_executor` has no direct table privileges.
- Dry run is the default state of every plan.
- One run per data subject at a time (Postgres advisory lock on the hashed identifier).

## 4. Data model

`sandbox` schema: the fictional company "Northwind Outfitters" that Orkiestro cleans. It is regenerated from a seed.

| Table | Purpose | Why it is hard |
|---|---|---|
| `customers` | Primary records | Decoys live here too |
| `orders`, `order_items` | Normal foreign keys | Invoices fall under legal hold (keep, redact name) |
| `analytics_events` | Copied by an ETL job: `email_sha256`, `customer_ref` as text, no FK | Missed by foreign-key traversal |
| `support_tickets` | Free text based on Bitext, with names, emails and order numbers filled into its placeholders | Mentions without the email ("order ORD-4411 never arrived") |
| `doc_chunks` | `embedding vector(768)`, `source_ticket_id` | Only found by semantic search or lineage |
| `legal_holds` | Rules such as "invoices kept 6 years" | Planner must not delete these |
| exports folder | `marketing_export.csv`, `app.log` | Outside the database |

`orkiestro` schema: the system's own state.

| Table | Key columns |
|---|---|
| `requests` | id, identifiers (jsonb), regime, received_at, due_at, status |
| `jobs` | id, request_id, kind, status, attempts, locked_at (queue via `FOR UPDATE SKIP LOCKED`) |
| `trace_steps` | run_id, seq, agent, kind (llm, tool, decision, error, retry), input, output, tokens_in, tokens_out, cost_usd, latency_ms |
| `hits` | run_id, store, locator, matched_value, path, verdict, confidence, evidence |
| `plan_items` | plan_id, hit_id, action, columns, reason, idempotency_key, status |
| `approvals` | plan_id, approved_by, plan_sha256, approved_at |
| `ledger` | seq, prev_hash, entry (jsonb), entry_hash: append-only (UPDATE and DELETE revoked), hash-chained |
| `reports` | run_id, body (jsonb), ed25519 signature |

## 5. Models and cost

| Use | Model (dev and tests) | Price per 1M tokens (paid tier, Gemini pricing page, Dec 15) |
|---|---|---|
| All three LLM roles | `google/gemini-3.1-flash-lite` via OpenRouter | $0.25 in / $1.50 out |
| Embeddings | `google/gemini-embedding-001` via OpenRouter, 768 dims (truncated and renormalized if the provider returns more) | $0.15 in |

- The model is one environment variable (`ORK_MODEL`). If the resolver's precision is too low on the dev split, we try a larger Flash model and report both. We do not decide that without numbers.
- Rough estimate, to be replaced by measurement: about 15 LLM calls per request at about 4k tokens in and 500 out, so 60k in plus 7.5k out, which is about $0.03 per request. The UI and the eval report the measured cost from the token counts the API returns.
- Gemini embeddings are vectors of up to 3072 numbers. pgvector's fast HNSW index only handles 2000 dimensions or fewer, so we ask the API for 768.

## 6. Failure modes

| Failure | Handling | Visible where |
|---|---|---|
| Gemini 429 / 5xx / timeout | Retry with exponential backoff plus jitter, max 4 attempts, 30 s timeout per call. Then the job goes back to the queue with a delay; after 3 job attempts the run is marked `failed` | Trace step `retry` |
| Invalid structured output | Pydantic validation. One repair call with the validation error included; then fail the step | Trace step `error` + `retry` |
| Agent loops or runs long | Max 25 tool calls per agent, cost cap per run (default $0.25) | Trace, run status `budget_exceeded` |
| Bad SQL from the agent | The error is returned to the agent as a tool result so it can correct itself; 5 s `statement_timeout` | Trace step `tool` with error |
| Prompt injection in data | Read-only role; the planner can only target matched hits; writes only via the guarded function | Red-team test case in the eval |
| Decoy misidentified | Rules first, LLM second, `uncertain` goes to the human, nothing runs before approval | Plan view shows the evidence |
| Plan changed after approval | Plan hash mismatch, so `apply_plan_item` raises | Ledger plus error in the trace |
| Worker crash mid-execution | Idempotency keys; the job resumes and skips done items | Ledger shows no duplicates |
| Legal hold conflict | Code overrides the LLM: `retain_legal_hold` with a column redaction where allowed | Plan and report |
| Two requests for the same person | Advisory lock; the second waits | Run status |
| Residual copy after execution | Prover triggers another Discovery round (max 2), then reports the residuals. It never claims "clean" when it is not | Report |
| Approval endpoint abuse on the public demo | Demo approval token per session; sandbox reset per demo session; rate limit | n/a |

## 7. Scalability story (for the README; built only as far as noted)

- Built: the Postgres job queue with `SKIP LOCKED`, which scales horizontally by running more worker processes with no broker; idempotent execution; per-request cost; advisory locks.
- Described, not built: connectors to other stores share the Discovery tool interface; multiple tenants via one schema per tenant.

## 8. Eval plan

- Generator: `evals/generate.py --seed N` builds the sandbox with Faker-generated people (Faker is credited). Each case has one subject whose copies are planted across all stores, plus 3-5 decoys: same name with a different email, a similar name, a shared address, an email one character off, and a household member in the same ticket.
- Background text: Bitext customer-support dataset (CDLA-Sharing-1.0, credited). Itself machine-generated; we describe it as public third-party text, not real customer data.
- Splits: seeds 1-20 for development and tuning, seeds 101-150 as the test set. The seed list and the generator's hash are committed before any prompt tuning. Test results are reported only from the test split.
- Metrics per store and overall:
  - Recall: planted copies actioned (deleted, redacted, or held with a reason) out of all planted copies.
  - Wrongful actions: decoy records touched. Target 0. Reported as a count, not hidden in a percentage.
  - Residuals after the Prover's re-scan.
  - Latency p50/p95, and cost per request from the API's token counts.
- Baselines on the same test split:
  1. Exact-identifier grep across all text columns and files.
  2. Foreign-key traversal from `customers` (stands in for map-based tools).
- Extra checks: prompt-injection tickets (must cause no writes), plan tampering after approval (must be refused), crash and resume (must not duplicate).
- One command: `make judge` starts Postgres in Docker, generates the test split, runs Orkiestro and both baselines, and prints the table. Results go to `evals/results/*.json` with the git commit and model id.

## 9. Stack

| Layer | Choice |
|---|---|
| Language | Python 3.14 (local and Docker image) |
| API and UI | FastAPI, Jinja2 templates, plain JS with Server-Sent Events for the live trace. No frontend build step |
| LLM | OpenRouter's OpenAI-compatible HTTP API via `httpx` (`orkiestro/openrouter.py`), plain function calling. Cost per call is the billed cost OpenRouter returns |
| Database | Postgres 17 + pgvector; `psycopg` 3; schema as plain SQL files |
| Signing | Ed25519 via `cryptography`; the public key is published in the README so anyone can verify a report |
| Tests | pytest; Gemini calls replaced by recorded fixtures in unit tests; live calls only in the eval |
| Local | `docker compose` with `pgvector/pgvector:pg17` |
| Hosting | Render free tier: one web service and one free Postgres ($0). Uptime monitor pings `/healthz` every 10 min to prevent spin-down. Database created during Phase 3 so the 30-day expiry falls after judging (Jan 1-8). Fallback for the database: Neon free tier |

## 10. Vertical slice (Phase 3, Dec 17-20)

One deletion request for one seeded subject goes through Discovery (tables + pgvector), Resolver, Planner, approval click, Executor and Prover, and ends in a report page. The trace shows live. Deployed and working in a private window. The exports folder, ledger signing, and the full eval are Phase 4.

Builder split, so no two builders write the same files:
- Builder A: `orkiestro/` (agents, tools, db, worker) + `sql/`
- Builder B: `web/` (templates, static JS) against the API contract written by the orchestrator in `docs/api.md`
- Tester: `evals/` (generator first, since the slice needs seeded data) + `tests/` fixtures
