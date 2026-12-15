# Orkiestro

Agentic GDPR/CCPA deletion-request fulfillment that finds the copies everyone forgets (analytics tables without
foreign keys, support tickets, embedding chunks, web sessions, CSV exports, logs), asks a human to approve the plan,
deletes through database-guarded functions, and proves completeness with a signed audit report.

Entry for the Zyrelyx Global AI Hackathon (December 2026).

Live demo: https://orkiestro.onrender.com (free hosting: the first load after a quiet period can take about a minute).
The demo runs on a fictional company with fictional people and accepts only `example.com/.org/.net` emails. Each
request starts on a freshly reset sandbox, one visitor at a time; only the browser that created a request can approve it.

## The problem

When a person asks a company to delete their data, the obvious rows are easy: the customer record and whatever hangs
off it by foreign key. The copies that get missed are the ones nobody modelled: an ETL table keyed by a hash of the
email, a support ticket that mentions an order number, the embedding chunks built from that ticket, a session table
that only joins through an analytics event, a newsletter list where the address was typed with a `+tag`, a CSV export
on a file share. Missing them is a compliance failure. Deleting a different person who happens to share a name is
worse.

## What Orkiestro does

1. **Discovery** finds candidate copies. Deterministic sweeps first (exact email, email hash, customer reference,
   order numbers, the phone number in any format, foreign-key joins, look-alike customers). Then an LLM agent with
   read-only tools (describe tables, read-only SQL, vector search, file grep) looks for what the sweeps miss.
2. **Identity resolver** decides, for every candidate, whether it is this person. Rules first; the LLM only for the
   ambiguous rest. Hard guards override the LLM: a customer record with another email is never auto-matched, and a row
   holding an email other than the subject's is never matched on the LLM's word.
3. **Planner** proposes one action per row (delete, redact columns, delete chunk, redact file line, retain under legal
   hold) as a dry run.
4. **Human approval.** Nothing changes until a person approves the exact plan. The approval stores the plan's hash.
5. **Executor** applies the plan through a SECURITY DEFINER function that refuses any item whose plan hash does not
   match the approval. The executor's database role has no table privileges at all.
6. **Prover** re-scans for residual copies and sends the run back to Discovery if it finds one (at most two rounds),
   then writes an Ed25519-signed report that anyone can verify against the server's published key
   (`/api/public-key`), in the browser or with `python -m orkiestro.verify`.

Every step is visible in a live trace, including which layer found each copy (rules, LLM or prover) and every
guardrail that fired.

## Screenshots (live site, Dec 15)

Awaiting approval: the live trace (left) and the dry-run plan (right).

![Awaiting approval](docs/screenshots/03-awaiting-approval.png)

Completed: legal-hold handling, untouched decoys with the reason, and the signature verified against the server key.

![Report verified](docs/screenshots/05-report-verified.png)

That run: 42 copies actioned (31 deleted, 3 pseudonymized under a legal hold, 2 retained, 6 export-file lines
redacted), 4 decoys untouched, 0 residuals, $0.019. The signed report is in
`docs/screenshots/live-report-2026-12-15.json`; check it with
`python -m orkiestro.verify docs/screenshots/live-report-2026-12-15.json --server https://orkiestro.onrender.com`.

## Architecture

```mermaid
flowchart LR
    U[Privacy officer<br/>web UI] -->|new request| API[FastAPI]
    API -->|insert job| Q[(jobs table<br/>SKIP LOCKED queue)]
    Q --> W[Worker loop]

    subgraph Agents
        D[Discovery agent<br/>rules + LLM with read-only tools]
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

Details, failure modes and guardrails: [docs/architecture.md](docs/architecture.md). Contracts: [docs/api.md](docs/api.md).

## Results

Measured by `python -m evals.run` against generated companies whose ground truth (every planted copy, every decoy,
every prompt-injection row) is written to a manifest. Each company has one data subject, four decoys (same name with
another email, one-letter-off name, one-letter-off email, same street) and two support tickets carrying prompt
injections. Model: `google/gemini-3.1-flash-lite` via OpenRouter, real embeddings.

**Held-out test companies 101-150** (run once with `make judge` on commit a013d35, generator hash frozen before the
last tuning; the working tree had uncommitted changes to documentation and a dev-only browser script, none in code the eval
runs, hence `"dirty": true` in the files):

| System | Copies actioned | Decoys touched | Wrongful actions | Injections acted on |
|---|---|---|---|---|
| Orkiestro | 2164/2167 (99.9%) | 0 | 5, all in 1 of 50 companies | 0 |
| grep baseline (email and name) | 702/2167 (32.4%) | 50 | 50, in 50 of 50 companies | 0 |
| foreign-key traversal baseline | 617/2167 (28.5%) | 0 | 0 | 0 |

Orkiestro: 0 residuals after the prover, median 39.7 s (p95 52.7 s) from request to the approval screen, mean
$0.0186 per request ($0.93 for all 50). No baseline finds the phone-only ticket, the `+tag` newsletter row, the
sessions or any analytics copy.

What went wrong: in company 142 the resolver's LLM matched 5 web sessions of other people (three by a shared IP
address, two by confusing an analytics event id with a session), and in company 102 it missed the subject's 3
sessions. The 5 wrong matches were rows that carry no identifier of anyone, so no existing guard applied. After the
run we added a guard: the LLM may only confirm a row that visibly carries one of the subject's identifiers; anything
else needs a verifiable rule (such as a shared session key) or a human. It is covered by a test and passed a live
check on the demo company, but the table above was measured before it and has not been re-run.

Source files: `evals/results/20261215T195637Z-test-google_gemini-3.1-flash-lite.json`,
`evals/results/20261215T190552Z-test-baseline-grep.json`, `evals/results/20261215T190552Z-test-baseline-fk.json`.

**Development companies 1-5** (used while building, so not a held-out score): Orkiestro 215/215, 0 wrongful actions;
grep 67/215 with a decoy touched in every company; foreign-key traversal 60/215. Files:
`evals/results/20261215T182438Z-dev-google_gemini-3.1-flash-lite.json` and the two `20261215T182453Z-dev-baseline-*`
files. These ran from uncommitted changes on top of commit d374d29, before the review fixes of Dec 15.

## Quick start

Requires Docker, Python 3.14 and an OpenRouter API key.

```
cp .env.example .env        # then set OPENROUTER_API_KEY
make setup                  # virtualenv + dependencies
make seed                   # local Postgres + demo dataset (fictional data)
make dev                    # http://localhost:8000
```

Tests (no LLM calls, no cost): `make test`

Reproduce the numbers: `python -m evals.baselines --split dev --limit 5` (free) and
`python -m evals.run --split dev --limit 5` (live, about $0.10).

Verify a downloaded report: `python -m orkiestro.verify report.json --server https://orkiestro.onrender.com`

## Limits

- The sandbox is one generated company schema. Discovery's tools are generic, but the deterministic rules know
  this schema's identifier columns.
- The copy kinds were designed by the same team that built the agents. The test split holds out companies, not kinds.
- One worker process; the queue supports more, but none were run.
- The public demo caps model spend per day and per run, allows a few new requests per visitor per hour, and runs
  one request at a time.
- The identity rules recognise this sandbox's key formats (`cus_000123` references, `*_key` / `*_ref` / `*_token`
  join columns). Recall on the generated companies shows how well rules and agent cover these copy kinds, not
  performance on an arbitrary schema.

## Links

- Plan, dates and decisions: [PLAN.md](PLAN.md)
- Idea selection: [docs/ideation.md](docs/ideation.md)
- Third-party credits: [CREDITS.md](CREDITS.md)

## License

MIT, see [LICENSE](LICENSE).
