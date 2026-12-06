SHELL := /bin/bash
PY ?= .venv/bin/python
UV ?= uv

.PHONY: setup api web dev test lint mock flow up down

setup:
	$(UV) venv --python 3.12
	$(UV) pip install -e ".[dev]"
	cd web && npm install
	mkdir -p runs

api:
	$(PY) -m uvicorn swarm.api.main:app --host 0.0.0.0 --port 8000 --reload --app-dir src

web:
	cd web && npm run dev

dev:
	@echo "run 'make api' and 'make web' in two terminals"

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check src worker tests

mock:
	$(PY) -m swarm.cli run --project mock --goal "reduce the smoke score"

flow:
	$(PY) -m swarm.cli info

up:
	docker compose up -d postgres

down:
	docker compose down
