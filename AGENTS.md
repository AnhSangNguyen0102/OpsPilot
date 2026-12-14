# OpsPilot — Project context for AI coding assistants

## What this project is
OpsPilot is an AI incident copilot for services running on Kubernetes.
When an alert fires, an agent investigates using READ-ONLY tools (metrics, logs,
k8s events, deploy history, runbooks), produces a structured report with ranked
hypotheses and numerically verifiable evidence, and may suggest an action.
Any action (rollback/scale/restart) runs ONLY after a human approves it.

This is a portfolio project. Correctness, safety and reproducible evaluation
matter more than features or UI polish.

## Tech stack
- Python 3.12, managed with uv (pyproject.toml + uv.lock)
- FastAPI, Pydantic v2, pydantic-settings, httpx, SQLAlchemy 2
- pytest, ruff (lint + format), mypy (strict on opspilot/ package)
- Docker, Helm, k3d (local), k3s on an Azure VM (cloud demo)
- Terraform (azurerm) for all cloud resources
- GitHub Actions with OIDC to Azure (no stored client secrets)

## Repository layout
shoplite/      target microservices (FastAPI) used to generate incidents
opspilot/      the copilot: api/, agent/, tools/, backends/, executor/, llm/
faults/        fault injection CLI
eval/          record, replay, scoring, labels/, snapshots/
loadtest/      locust scenarios
deploy/        helm/, k8s/, prometheus-rules/, terraform/
docs/          research/, adr/, runbooks/
tests/         unit/, integration/

## Non-negotiable rules
1. Never commit secrets. Config comes from environment variables via pydantic-settings.
   Provide `.env.example` with placeholder values only.
2. The agent must never get write access. Write actions live only in opspilot/executor/
   behind an allowlist and an explicit approval.
3. Code that reads telemetry must go through the TelemetryBackend interface
   (live and snapshot implementations). Never call `datetime.now()` directly in
   tools or agent code; use the backend clock.
4. Every new module ships with unit tests. Tests must not call real LLM APIs or
   real cloud resources; use fakes.
5. Keep changes small and focused on the requested task. Do not refactor
   unrelated code. Do not add dependencies without saying why.
6. Type hints everywhere; `uv run ruff check`, `uv run ruff format --check`,
   `uv run mypy opspilot` and `uv run pytest` must pass before a task is done.

## Working style
- If a requirement is ambiguous, ask before implementing.
- At the end of each task, summarize: files changed, how to run/verify,
  and any assumptions or open questions.