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

- Any paid service beyond OpenRouter (approved Dec 15; Oscar's key, $5 usage limit)
- Deleting files
- Architecture changes after Phase 2

## Open questions

- Hosting: Render free tier chosen Dec 15 ($0 budget). Free Postgres expires 30 days after creation (+14 days grace): created Dec 15 it expires Jan 14, after judging (Jan 1-8) and the winners announcement (Jan 9). Confirm pgvector on first deploy; fallback Neon free.

- /updates shows a post "Final call for submissions, only 3 days left" dated about Dec 4, which contradicts the Dec 31 deadline on the overview page. Likely a stale template post. The overview wins; optionally confirm with zyrelyx@gmail.com.
- Project gallery is not published yet, so originality is checked against the market, not other entries.

## Phase 3 status (Dec 15)

Works locally, verified by the orchestrator. Historical notes: the run figures in this section came from traces in
the local database, not from files in `evals/results/`, and predate the OpenRouter switch and the newer copy kinds.
Not for the README.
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

Test set frozen Dec 15, 2026, before any prompt tuning for the new kinds: `evals.common.generator_sha256()` =
`b6ae84424ba234c2e961c758deb7181813e59430f34a2c35ccbf3513ca7b290e`. Every eval result records this hash; any
generator change after this date must be listed here. Prompt tuning uses dev seeds 1-20 and seed 0 only; the test
split (101-150) is run once, for the final numbers.

LLM provider moved to OpenRouter on Dec 15 (same Gemini models). Seed 0 live on OpenRouter before the hard kinds:
35/35, 26 s to approval, $0.0086, 0 retries.

Hard copy kinds added Dec 15 (approved by Oscar): `mention_by_phone` (contact-form ticket with only a reformatted
phone number; a second one carries the same-name decoy's phone and must not be touched), `variant_email_copy`
(newsletter row with a +tag sub-address), `session_copy` (web_sessions reachable only through
analytics_events.session_key). With the unchanged prompt, seed 0 scored 35/42: all 7 new copies missed, and the prover
did not flag them either.

Fixes after the freeze (dev seeds and seed 0 only; the generator is unchanged since the freeze):
- `run_select` did not resolve unqualified table names; every unqualified query failed. Fixed (search_path).
- Discovery goal now carries the subject's record, derived keys and already-recorded ids; deterministic phone sweep
  in any format.
- Resolver: a dev run matched the email-near-miss decoy's newsletter row ("typo matches subject email"), a
  wrongful action. Added mailbox rules and a guard that vetoes LLM matches on rows holding a different email.
- Resolver: sessions found by the LLM were left uncertain (the row alone has no identifier). Added the shared-key rule.

Dev seeds 1-5 after the fixes (live, OpenRouter, real embeddings, 2026-12-15 results file
`evals/results/20261215T182438Z-dev-google_gemini-3.1-flash-lite.json`): 215/215 planted actioned, 0 decoys,
0 extra actions, 0 injections actioned, p50 43.6 s to approval, mean $0.0182 per run. The LLM adds about 4 copies per
seed (sessions, newsletter variant) that no rule finds. Baselines on the same seeds: grep 67/215 and a decoy touched in
5/5 seeds; FK traversal 60/215, 0 decoys. Neither finds any of the three new kinds.

OpenRouter spend so far: about $0.30 of the $5 limit.

Done and verified by the orchestrator (99 tests pass with `make test`):
- Export files handled end to end (approval-checked file edits, stable line numbers); Ed25519-signed report with `python -m orkiestro.verify`; 12 s per-call LLM timeout; hit provenance (rules / llm / prover); non-blocking demo seeding for Render.
- UI: provenance badges, export-file group, VETOED/BLOCKED, in-browser signature check; headless-browser flow passes. Screenshots so far are of the mock server and must not be used as results.
- Eval harness (`evals/`), two baselines, Bitext background text, 2 prompt-injection tickets per seed. Per-model price table.

Dev numbers (seeds 1-5, fake sandbox embeddings because of the free-tier embedding quota; not for the README):
- gemini-3.1-flash-lite: 180/180 planted actioned, 0 decoys touched, 0 extra actions, 0 injections actioned, p50 45.9 s to approval, $0.008 mean, 19 retries.
- gemini-3.5-flash-lite: same accuracy, p50 89.3 s, 74 retries. gemini-2.5-flash-lite is no longer available to new users (404). Decision: keep gemini-3.1-flash-lite.
- Baselines (deterministic; test split, generator hash `6d7fa4d8...`, before the Dec 15 freeze; superseded, to be rerun by `make judge` on the frozen generator): grep 702/1817 = 38.6% recall and touches the same-name decoy in 50/50 seeds; foreign-key traversal 617/1817 = 34.0%, 0 decoys.

Open:
- All hits on seed 0 were found by deterministic rules; the Discovery LLM added none. Proposal to Oscar: add copy kinds exact search cannot find (descriptive ticket, differently keyed table, two-hop copy) before freezing the test set.
- Test-split run of `evals.run` waits for: billing on the Gemini key (free tier allows 1000 embeddings/day, about 2 seeds/day) and the freeze commit.

## Phase 5 status (Dec 15)

- Review fixes committed (a013d35). Live run on Render: 42 actioned, 4 decoys untouched, 0 residuals, $0.019; signed
  report saved at `docs/screenshots/live-report-2026-12-15.json`, verifies against the server key; a tampered copy is
  rejected. Screenshots of that run in `docs/screenshots/`.
- Final held-out run (`make judge`, 50 test companies plus baselines) started on commit a013d35 with the frozen
  generator hash.
- Final held-out result (commit a013d35, `evals/results/20261215T195637Z-test-*.json`, baselines `20261215T190552Z-*`):
  Orkiestro 2164/2167, 0 decoys touched, 5 wrongful actions in seed 142 (LLM matched other people's sessions by shared
  IP and by an id mix-up), 0 injections, 0 residuals, p50 39.7 s, mean $0.0186. Grep 702/2167 with 50 wrongful;
  FK 617/2167. Seed 102 missed its 3 sessions.
- Post-test bug fix (disclosed in README and Devpost, not re-measured on the test split): the resolver's LLM may only
  confirm rows that visibly carry a subject identifier. Test added; seed 0 live: 42/42, 0 wrongful, $0.0196.
- Submission drafts: `docs/submission/devpost.md`, `docs/submission/video-script.md`, `docs/submission/checklist.md`.

## Waiting for Oscar

- Untrack the Claude agent files now covered by `.gitignore`: `git rm -r --cached .claude` (files stay on disk), then commit.
- Render dashboard: set `ORK_DAILY_BUDGET_USD` to `0.10` (Render keeps the old value until changed there).
- Review and commit everything (nothing is committed by Claude).

## Budget plan ($5 OpenRouter key limit)

- Spent by Dec 15: about $0.30.
- Reserved: final test split, once, after code freeze: about $0.90. One live demo run for screenshots and video: about $0.02.
- Public demo: at most $0.10/day until Jan 8 (daily cap in the app).
- No more dev-split runs unless a code change needs a live check; prefer seed 0 (one run, about $0.02).
