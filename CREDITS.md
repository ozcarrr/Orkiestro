# Credits

Every third-party component used in this project: libraries, templates, models, APIs, datasets. This list is mirrored in the Devpost submission.

| Component | Type | License | Used for | Link |
|---|---|---|---|---|
| Gemini API (`gemini-3.1-flash-lite`, `gemini-embedding-001`) | Pre-trained models via public API | Google API terms | Agent reasoning, embeddings | https://aistudio.google.com/docs/pricing |
| Bitext customer-support dataset (planned, Phase 4) | Dataset | CDLA-Sharing-1.0 | Background text for seeded support tickets in the eval sandbox | https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset |
| FastAPI | Library | MIT | HTTP API, SSE | https://github.com/fastapi/fastapi |
| Uvicorn | Library | BSD-3-Clause | ASGI server | https://github.com/encode/uvicorn |
| Jinja2 | Library | BSD-3-Clause | HTML templates | https://github.com/pallets/jinja |
| psycopg 3 | Library | LGPL-3.0 | Postgres driver | https://github.com/psycopg/psycopg |
| pgvector (extension and Python client) | Library | PostgreSQL License / MIT | Vector search | https://github.com/pgvector/pgvector |
| Pydantic | Library | MIT | Structured output validation | https://github.com/pydantic/pydantic |
| google-genai | Library | Apache-2.0 | Gemini API client | https://github.com/googleapis/python-genai |
| cryptography | Library | Apache-2.0 / BSD | Report signing (Ed25519) | https://github.com/pyca/cryptography |
| python-dotenv | Library | BSD-3-Clause | Load .env | https://github.com/theskumar/python-dotenv |
| Faker | Library | MIT | Fictional people for the sandbox | https://github.com/joke2k/faker |
| pytest, HTTPX | Library | MIT / BSD-3-Clause | Tests | https://github.com/pytest-dev/pytest |
| PostgreSQL 17 (pgvector/pgvector Docker image) | Database | PostgreSQL License | Storage | https://hub.docker.com/r/pgvector/pgvector |

Code written by the team during the hackathon window (Dec 1-31, 2026) is not listed here.
