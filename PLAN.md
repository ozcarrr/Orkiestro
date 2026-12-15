# PLAN

Orkiestro: Zyrelyx Global AI Hackathon entry. Agentic data-subject request fulfillment with proof of completeness (see docs/ideation.md). Source of truth: https://zyrelyx-global-ai-hackathon.devpost.com/ (overview, /rules, /resources, /updates). Re-read at the start of every phase.

## Deadlines

- Official: Dec 31, 2026, 10:15 EST = 15:15 UTC = 12:15 Santiago (UTC-3). Confirmed on the overview page, Dec 15.
- Internal: Dec 30, 2026, 20:00 Santiago. Dec 31 morning is buffer only.

## Phases

| Phase | Dates | Output | Gate |
|---|---|---|---|
| 0 Setup | Dec 14-15 | Repo skeleton, CREDITS.md, subagent definitions, this file | done |
| 1 Ideation | Dec 14-15 | docs/ideation.md: scored table, chosen idea, problem statement, user, buyer, 60 s demo story | done: Orkiestro |
| 2 Architecture | Dec 16 | docs/architecture.md: diagram, agents with tools and I/O, data model, failure modes, eval plan | drafted Dec 15, awaiting Oscar |
| 3 Vertical slice | Dec 17-20 | One input through every agent to one visible output, deployed, works in incognito | local slice done Dec 15; deploy waiting for Oscar |
| 4 Depth | Dec 21-26 | Guardrails, retries, human approval, trace UI, eval harness with real numbers, cost per run. Red-team review Dec 26 | eval numbers from script |
| 5 Docs and video | Dec 27-29 | Code freeze Dec 27 (bug fixes only). README, architecture summary, Devpost text, video script, recording | video 2-4 min |
| 6 Submit | Dec 30 | Submission checklist complete, submitted | submitted |

## Rubric (from overview page)

| Criterion | Weight |
|---|---|
| Technical Architecture & Engineering Depth | 35% |
| Innovation & Originality | 25% |
| Real-World Utility & Scalability | 25% |
| Execution & Demo Clarity | 15% |

The overview page lists "Real-World Utility & Scalability (25%)" twice (page typo; weights would sum to 125%). We treat it as one criterion.

## Hard rules

- All core code, prompts, assets written Dec 1-31, 2026. No code from other projects.
- Every third-party library, template, model, API, dataset listed in CREDITS.md and on Devpost.
- No fabricated numbers. Every number shown comes from a script in this repo.
- Eligibility: students only, age of majority. Team up to 4, all listed on Devpost.
- Nothing is committed or pushed by Claude or subagents. Oscar commits.

## Decisions needing Oscar

- Any paid service beyond Gemini via Google AI Studio (approved Dec 15, paid with student credits)
- Deleting files
- Architecture changes after Phase 2

## Open questions

- Hosting: Render free tier chosen Dec 15 ($0 budget). Free Postgres expires 30 days after creation (+14 days grace): created Dec 15 it expires Jan 14, after judging (Jan 1-8) and the winners announcement (Jan 9). Confirm pgvector on first deploy; fallback Neon free.

- /updates shows a post "Final call for submissions, only 3 days left" dated about Dec 4, which contradicts the Dec 31 deadline on the overview page. Likely a stale template post. The overview wins; optionally confirm with zyrelyx@gmail.com.
- Project gallery is not published yet, so originality is checked against the market, not other entries.

## Phase 3 status (Dec 15)

Works locally, verified by the orchestrator:
- 62 tests pass (`make test`): backend 28, generator 30, UI 4. Full all-seeds generator run: 100 passed (tester's run).
- Two end-to-end runs on the demo data (seed 0) with real Gemini through the API: both completed, 29/29 planted database copies actioned, 0 decoys touched, 0 actions outside the ground truth, 0 residuals. Cost $0.044 and $0.021 per request. Database guardrail refused the pre-approval write (real DB error, visible in the trace).
- Docker image builds and serves `/healthz`.

Integration changes by the orchestrator (Dec 15, all tested):
- Resolver hard veto: a customer record with a different email is never auto-matched, even if the LLM says so; it becomes `uncertain` (guardrail step in the trace).
- Deterministic look-alike sweep (similar name, near-identical email, same street) so every decoy is surfaced and explicitly rejected.
- Discovery stop rule: ends after 8 tool calls without a new hit.
- Generator tests moved to their own database. 65 tests pass.
- Third live run after these changes: 29/29 planted database copies actioned, all 4 decoys surfaced and rejected, 0 touched, 0 residuals, $0.013, 19 LLM calls.

Known gaps (Phase 4 backlog, in priority order):
1. Export files (6 of 35 planted copies in seed 0) are not discovered or executed yet.
2. Latency: about 2 min to reach approval. The time is Gemini, not our code: single calls took 10-18 s for small prompts, and one hung 30 s before a 503. Try a 12 s per-call timeout with fast retry, and measure `gemini-2.5-flash-lite` against `gemini-3.1-flash-lite`.
3. Eval harness (`make judge`) with baselines; Bitext text; report signing (Ed25519); prover vector threshold (0.80) untuned.
4. UI not yet checked in a real browser (only HTTP-level tests).
5. Report which hits came from deterministic sweeps versus the LLM, so the README does not overclaim agent autonomy.

## Phase 4 status (Dec 15, in progress)

Done and verified by the orchestrator (99 tests pass with `make test`):
- Export files handled end to end (approval-checked file edits, stable line numbers); Ed25519-signed report with `python -m orkiestro.verify`; 12 s per-call LLM timeout; hit provenance (rules / llm / prover); non-blocking demo seeding for Render.
- UI: provenance badges, export-file group, VETOED/BLOCKED, in-browser signature check; headless-browser flow passes. Screenshots so far are of the mock server and must not be used as results.
- Eval harness (`evals/`), two baselines, Bitext background text, 2 prompt-injection tickets per seed. Per-model price table.

Dev numbers (seeds 1-5, fake sandbox embeddings because of the free-tier embedding quota; not for the README):
- gemini-3.1-flash-lite: 180/180 planted actioned, 0 decoys touched, 0 extra actions, 0 injections actioned, p50 45.9 s to approval, $0.008 mean, 19 retries.
- gemini-3.5-flash-lite: same accuracy, p50 89.3 s, 74 retries. gemini-2.5-flash-lite is no longer available to new users (404). Decision: keep gemini-3.1-flash-lite.
- Baselines (deterministic; test split): grep 702/1817 = 38.6% recall and touches the same-name decoy in 50/50 seeds; foreign-key traversal 617/1817 = 34.0%, 0 decoys.

Open:
- All hits on seed 0 were found by deterministic rules; the Discovery LLM added none. Proposal to Oscar: add copy kinds exact search cannot find (descriptive ticket, differently keyed table, two-hop copy) before freezing the test set.
- Test-split run of `evals.run` waits for: billing on the Gemini key (free tier allows 1000 embeddings/day, about 2 seeds/day) and the freeze commit.

## Waiting for Oscar

- Deploy to Render: needs your Render account, `GEMINI_API_KEY` set in the Render dashboard, and the free database (safe to create from Dec 15: expires Jan 14, after judging). Blueprint is ready in `render.yaml`. Unknown: whether Render's free Postgres allows `CREATE ROLE` (needed for the read-only agent role); fallback Neon free.
- Review and commit everything (nothing is committed).
