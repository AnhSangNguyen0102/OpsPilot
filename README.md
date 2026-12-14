# OpsPilot

OpsPilot is an AI incident copilot for services running on Kubernetes. When an alert fires, an investigation agent uses read-only tools across metrics, logs, Kubernetes events, deploy history, and runbooks to produce a structured incident report with ranked hypotheses and numerically verifiable evidence, while gating any remediation actions behind explicit human approval.

## Development

Install dependencies (Python 3.12 via `uv`):

```bash
make install
```

Run individual checks or the full verification suite:

```bash
make lint       # ruff lint and format check
make format     # auto-format and fix lint issues
make typecheck  # strict mypy check on opspilot/
make test       # pytest with coverage on opspilot/
make check      # lint + typecheck + test
```

## Results

TODO
