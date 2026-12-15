# Devpost submission text: Orkiestro

Paste each section into the matching Devpost field. Held-out numbers come from `make judge` (result files
`evals/results/20261215T195637Z-test-*.json` and `20261215T190552Z-test-baseline-*.json`); do not change them by hand.

## Tagline

Agents that find every copy of a person's data, delete it only after a human approves, and prove it is gone.

## Inspiration

A GDPR or CCPA deletion request looks simple: delete the customer. In practice the person's data has been copied by
ETL jobs, support tools, search indexes and exports that nobody mapped. A table keyed by a hash of the email has no
foreign key back to the customer. A support ticket mentions an order number. An embedding index holds chunks of that
ticket. A newsletter tool stored the address with a `+tag`. A session table joins to the person only through an
analytics event. Missing any of these is a compliance failure; deleting a different person who shares a name is
worse. Existing tools either map data up front (and miss what was never mapped) or grep for identifiers (and hit
look-alikes). We wanted an agent system that searches like an investigator, but can only act through guardrails a
compliance officer can trust.

## What it does

A privacy officer enters a request (email, optionally name and phone; GDPR or CCPA). Orkiestro then:

1. **Discovers** candidate copies. Deterministic sweeps run first (exact email, email hash, customer reference, order
   numbers, the phone in any format, foreign-key joins, look-alike customers). Then an LLM agent with read-only tools
   (describe tables, read-only SQL, vector search, file grep) looks for what the sweeps cannot see, such as a session
   table reachable only through analytics events, or a `+tag` variant of the email in a newsletter list.
2. **Resolves identity** for every candidate: rules first, the LLM only for ambiguous rows, and hard code guards the
   LLM cannot overrule (a row holding another person's email or key is never matched).
3. **Plans** one action per row (delete, redact columns, delete embedding chunk, redact a file line, retain under a
   legal hold) as a dry run.
4. **Waits for human approval.** The approval stores the SHA-256 hash of the exact plan.
5. **Executes** through a Postgres SECURITY DEFINER function that refuses any item whose plan hash no longer matches
   the approval. The executor's database role has no table privileges.
6. **Proves** completeness: a re-scan for residual copies (another discovery round if needed, at most two), then an
   Ed25519-signed report that anyone can verify against the server's published key, in the browser or from the
   command line.

Every step streams to a live trace: each model call with tokens, cost and latency, each tool call, which layer found
each copy, and every guardrail that fired.

## How we built it

- **Orchestration:** a plain Python state machine over a Postgres job queue (`FOR UPDATE SKIP LOCKED`), one advisory
  lock per data subject, idempotent plan items, bounded retries with backoff, per-call timeouts, a per-run budget and
  a daily budget. No agent framework: every transition is explicit and tested.
- **Agents:** Discovery (rules plus a function-calling LLM), Identity resolver (rules, LLM for the rest, code guards),
  Planner (LLM with structured output, then deterministic post-processing), Executor and Prover (deterministic).
  Structured outputs are validated with Pydantic, with one repair call.
- **Guardrails in the database, not in prompts:** the LLM's tools connect as a role with SELECT on the sandbox only,
  in read-only transactions with a 5 s statement timeout. Writes are possible only through `apply_plan_item`, which
  checks the approval and the plan hash. Prompt injections planted in support tickets cannot write anything.
- **Models:** `google/gemini-3.1-flash-lite` and `google/gemini-embedding-001` (768 dimensions, pgvector HNSW) via
  OpenRouter. The cost of each call is the billed cost the API returns.
- **Stack:** FastAPI, server-sent events and vanilla JavaScript, PostgreSQL 17 with pgvector, psycopg 3, Ed25519 via
  `cryptography`. Deployed on Render.
- **Evaluation:** a generator builds fictional companies with planted copies of one data subject across 11 kinds,
  four decoys per company (same name with another email, a one-letter-off name, a one-letter-off email, the same
  street) and two prompt-injection tickets, and writes the ground truth to a manifest. `python -m evals.run` scores
  recall, wrongful actions, injections acted on, residuals, latency and cost; `python -m evals.baselines` scores grep
  and foreign-key traversal on the same companies. The test companies were frozen (generator hash recorded) before
  the last round of tuning and run once.

## Results

Held-out test companies 101-150, run once with `make judge` on commit a013d35 (test set frozen before the last
tuning):

| System | Copies actioned | Decoys touched | Wrongful actions | Injections acted on |
|---|---|---|---|---|
| Orkiestro | 2164/2167 (99.9%) | 0 | 5, all in 1 of 50 companies | 0 |
| grep baseline | 702/2167 (32.4%) | 50 | 50, in every company | 0 |
| foreign-key baseline | 617/2167 (28.5%) | 0 | 0 | 0 |

Median time to the approval screen: 39.7 s (p95 52.7 s). Mean cost per request: $0.0186. 0 residuals.

The 5 wrongful actions were web sessions of other people that the resolver's LLM matched in one company (by a shared
IP address, and by confusing an analytics event id with a session). We report them as measured. After the run we
added a guard that lets the LLM confirm only rows visibly carrying one of the subject's identifiers; it is tested and
passed a live check on the demo company, but the held-out table was measured before it.

Live deployment, one run on the demo company (Dec 15): 42 copies actioned (31 deleted, 3 pseudonymized, 2 kept under
legal hold, 6 export-file lines redacted), 4 decoys untouched, 0 residuals, $0.019 (signed report:
`docs/screenshots/live-report-2026-12-15.json`). The report
verified in the browser and with `python -m orkiestro.verify --server`; a copy with one changed number was rejected.

## Challenges we ran into

- **The LLM made a wrongful match.** On a development run, the resolver's LLM matched a newsletter row belonging to the
  decoy whose email differs by one letter, reasoning "typo matches subject email". We added a code guard: a row is
  matched on email only if it holds the subject's exact mailbox (up to case and a `+tag`), and an LLM match on a row
  holding another email or another customer's key is downgraded to human review.
- **Our own tool hid the agent's best idea.** The agent went straight for the right table, but every query failed
  because the read-only SQL tool did not resolve unqualified table names. The trace made this visible in one look.
- **Copies with no identifier at all.** A web session row holds only an IP address and a browser string. The LLM found
  the sessions but could not justify them. We added a deterministic rule: a row is matched when a key column
  (`*_key`, `*_ref`, `*_token`) equals that column on a row already matched to the subject.
- **An adversarial review of our own code** found a forged-report path (verification trusted the key inside the
  report), a way for the LLM to hide rows behind a fake legal hold, and spend that the daily budget did not stop. All
  were fixed and tested before the final run.
- **The held-out run caught one more failure.** In one of 50 test companies the LLM matched other people's sessions,
  rows that carry no identifier at all, so none of our guards applied. We disclose it rather than re-tune on the test
  set, and closed the gap with a general rule: the LLM may only confirm rows that show one of the subject's
  identifiers.
- **Budget:** the whole project ran on a $5 model budget, so every live run was planned.

## Accomplishments that we're proud of

- Guardrails a reviewer can check in SQL: the database itself refuses unapproved or altered plans.
- A signed, independently verifiable report instead of "trust us, it is deleted".
- An evaluation with ground truth, decoys, injections, two baselines and a test set frozen before tuning, with every
  number in this text traceable to a result file in the repo.

## What we learned

Most of the reliability came from deciding what the LLM should not decide. The agent is good at exploring an unknown
schema; identity decisions with legal consequences belong to rules and to a human, with the LLM's view shown as
evidence.

## What's next

Connectors beyond one Postgres database and a folder of exports (object storage, SaaS APIs), one sandbox per tenant,
and identity rules that learn a schema's key formats from its documentation instead of from code.

## Built with

Python, FastAPI, Uvicorn, Jinja2, PostgreSQL, pgvector, psycopg, Pydantic, cryptography (Ed25519), OpenRouter,
Google Gemini (gemini-3.1-flash-lite, gemini-embedding-001), Faker, Bitext customer-support dataset, pytest,
Playwright, Docker, Render.

## Links

- Live demo: https://orkiestro.onrender.com
- Code: https://github.com/ozcarrr/Orkiestro
