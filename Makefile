.PHONY: setup test lint format typecheck dev console scenarios schemas validate-recipes golden ci

BACKEND := backend
UV := cd $(BACKEND) && uv run

setup:
	cd $(BACKEND) && uv sync
	-cd $(BACKEND) && uv run pre-commit install --config ../.pre-commit-config.yaml

test:
	$(UV) pytest

lint:
	$(UV) ruff check .
	$(UV) ruff format --check .
	$(UV) lint-imports

format:
	$(UV) ruff format .
	$(UV) ruff check --fix .

typecheck:
	$(UV) mypy app tests

dev:
	$(UV) uvicorn app.api.main:app --reload

console:
	$(UV) python -m app.console --recipe ../data/recipes/pancakes.json

scenarios:
	$(UV) python -m app.scenarios ../data/scenarios

schemas:
	$(UV) python ../scripts/export_schemas.py

validate-recipes:
	$(UV) python -m app.recipes.validate ../data/recipes/*.json

golden:
	$(UV) python ../scripts/make_golden.py

ci: lint typecheck test
