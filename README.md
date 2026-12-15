# Orkiestro

Agentic GDPR/CCPA deletion-request fulfillment that finds the copies everyone forgets (derived tables, logs, exports, embeddings) and proves they are gone. Entry for the Zyrelyx Global AI Hackathon (Dec 2026). Work in progress.

## Architecture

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

Details: [docs/architecture.md](docs/architecture.md)

## Status

Working locally: Discovery, Resolver, Planner, human approval, Executor and Prover over the Postgres tables and pgvector chunks of the demo dataset, with a live trace UI. Not built yet: export-file discovery and execution, report signing, the eval harness, and the public deployment. See [PLAN.md](PLAN.md).

## Quick start

Requires Docker, Python 3.14 and an OpenRouter API key.

```
cp .env.example .env        # then set OPENROUTER_API_KEY
make setup                  # virtualenv + dependencies
make seed                   # local Postgres + demo dataset (fictional data)
make dev                    # http://localhost:8000
```

Tests (no Gemini calls): `make test`

## Links


- Plan and dates: [PLAN.md](PLAN.md)
- Idea selection: [docs/ideation.md](docs/ideation.md)
- Third-party credits: [CREDITS.md](CREDITS.md)

## License

MIT, see [LICENSE](LICENSE).
