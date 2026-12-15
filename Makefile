PY := .venv/bin/python

.PHONY: setup db seed dev test judge

setup:            ## create venv and install dependencies
	python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

db:               ## start local Postgres + pgvector
	docker compose up -d --wait

seed: db          ## build the demo sandbox (seed 0)
	$(PY) -m sandbox.generate --seed 0 --exports-dir var/exports --manifest-dir var/manifests

dev: db           ## run the app on http://localhost:8000
	.venv/bin/uvicorn orkiestro.app:app --reload --port 8000

test: db          ## run all tests (no Gemini calls)
	$(PY) -m pytest -q tests web

judge: db         ## full eval on the frozen test split: Orkiestro vs baselines (real Gemini calls)
	$(PY) -m evals.baselines --split test
	$(PY) -m evals.run --split test
