UV ?= $(shell command -v uv 2>/dev/null || echo $(HOME)/.local/bin/uv)
PYTHON_VERSION ?= 3.13
DATASET ?= cadets_e3
CONFIG ?= configs/default.yaml

.PHONY: setup lint typecheck test test-all api web web-check reproduce report docs-check

setup:
	$(UV) sync --python $(PYTHON_VERSION) --dev
	npm --prefix web install

lint:
	$(UV) run ruff check src tests scripts
	$(UV) run ruff format --check src tests scripts

typecheck:
	$(UV) run mypy src/provchain

test:
	$(UV) run pytest tests/unit -q

test-all:
	$(UV) run pytest tests -q
	npm --prefix web run typecheck
	npm --prefix web run lint
	npm --prefix web run test
	npm --prefix web run build

api:
	$(UV) run provchain api

web:
	npm --prefix web run dev -- --host 0.0.0.0 --port 5173

web-check:
	npm --prefix web run typecheck
	npm --prefix web run lint
	npm --prefix web run test
	npm --prefix web run build

reproduce:
	$(UV) run provchain run --dataset $(DATASET) --config $(CONFIG)

report:
	$(UV) run provchain report

docs-check:
	@echo "docs-check is scheduled for Phase 8 (not yet implemented)." >&2
	@exit 1
