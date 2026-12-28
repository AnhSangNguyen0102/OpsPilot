.PHONY: install lint format typecheck test check eval tf-check

install:
	uv sync --all-groups

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy opspilot faults eval

test:
	uv run pytest

check: lint typecheck test

# Replays the snapshots (needs them, and GEMINI_API_KEY for answers not stored yet), then
# writes the tables and charts. With all answers stored it calls no model.
eval:
	uv run python -m eval.replay --split dev --runs 1
	uv run python -m eval.report --split dev

tf-check:
	cd deploy/terraform && terraform fmt -check -recursive && terraform init -backend=false -input=false && terraform validate && terraform test
	cd deploy/terraform/github-oidc && terraform init -backend=false -input=false && terraform validate && terraform test
