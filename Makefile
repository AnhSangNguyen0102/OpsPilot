.PHONY: install lint format typecheck test check

install:
	uv sync --all-groups

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy opspilot

test:
	uv run pytest

check: lint typecheck test
