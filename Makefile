.PHONY: install lint format typecheck test check tf-check

install:
	uv sync --all-groups

lint:
	uv run ruff check .
	uv run ruff format --check .

format:
	uv run ruff format .
	uv run ruff check --fix .

typecheck:
	uv run mypy opspilot faults

test:
	uv run pytest

check: lint typecheck test

tf-check:
	cd deploy/terraform && terraform fmt -check -recursive && terraform init -backend=false -input=false && terraform validate && terraform test
	cd deploy/terraform/github-oidc && terraform init -backend=false -input=false && terraform validate && terraform test
