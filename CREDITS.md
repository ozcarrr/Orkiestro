# Credits

Every third-party component used in this project: libraries, templates, models, APIs, datasets. This list is mirrored in the Devpost submission.

| Component | Type | License | Used for | Link |
|---|---|---|---|---|
| OpenRouter API | Public API (model router) | OpenRouter terms | Access to the models below | https://openrouter.ai |
| Google Gemini models (`google/gemini-3.1-flash-lite`, `google/gemini-embedding-001`) via OpenRouter | Pre-trained models | Google terms via OpenRouter | Agent reasoning, embeddings | https://openrouter.ai/google/gemini-3.1-flash-lite |
| Bitext customer-support dataset, revision 430d1a89bd93bd1fa23c16f29dd53e73f0087443 (downloaded at generation time, not redistributed) | Dataset | CDLA-Sharing-1.0 | Background support-ticket text in the generated sandbox | https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset |
| FastAPI | Library | MIT | HTTP API, SSE | https://github.com/fastapi/fastapi |
| Uvicorn | Library | BSD-3-Clause | ASGI server | https://github.com/encode/uvicorn |
| Jinja2 | Library | BSD-3-Clause | HTML templates | https://github.com/pallets/jinja |
| psycopg 3 | Library | LGPL-3.0 | Postgres driver | https://github.com/psycopg/psycopg |
| pgvector (extension and Python client) | Library | PostgreSQL License / MIT | Vector search | https://github.com/pgvector/pgvector |
| Pydantic | Library | MIT | Structured output validation | https://github.com/pydantic/pydantic |
| HTTPX | Library | BSD-3-Clause | HTTP client for the OpenRouter API | https://github.com/encode/httpx |
| cryptography | Library | Apache-2.0 / BSD | Report signing (Ed25519) | https://github.com/pyca/cryptography |
| python-dotenv | Library | BSD-3-Clause | Load .env | https://github.com/theskumar/python-dotenv |
| Faker | Library | MIT | Fictional people for the sandbox | https://github.com/joke2k/faker |
| pytest, HTTPX | Library | MIT / BSD-3-Clause | Tests | https://github.com/pytest-dev/pytest |
| Playwright + Chromium (dev only, `requirements-dev.txt`) | Library / browser | Apache-2.0 / BSD-3-Clause | Headless browser check and screenshots of the UI | https://github.com/microsoft/playwright-python |
| PostgreSQL 17 (pgvector/pgvector Docker image) | Database | PostgreSQL License | Storage | https://hub.docker.com/r/pgvector/pgvector |

Code written by the team during the hackathon window (Dec 1-31, 2026) is not listed here.
