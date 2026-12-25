# Runbooks

Read-only reference material the agent searches with `search_runbooks` (task 4.4).

| File | Problem |
|---|---|
| [application-errors.md](application-errors.md) | HTTP 500 or slowness from a service's own code |
| [bad-configuration.md](bad-configuration.md) | Release with a wrong environment variable |
| [db-pool-exhausted.md](db-pool-exhausted.md) | Database connection pool exhausted |
| [image-pull-backoff.md](image-pull-backoff.md) | New pods cannot pull their image (ImagePullBackOff) |
| [no-replicas.md](no-replicas.md) | Service scaled to zero or without ready pods |
| [oom-killed.md](oom-killed.md) | Container killed for memory (OOMKilled) |
| [payment-provider.md](payment-provider.md) | External payment provider slow or not answering |
| [postgres-latency.md](postgres-latency.md) | Slow PostgreSQL |
| [redis-latency.md](redis-latency.md) | Slow or unreachable Redis cache |
| [traffic-spike.md](traffic-spike.md) | Short traffic spike without a fault (false alarm) |

Rules for a runbook:

- One problem per file. The `#` heading is the title the agent cites.
- Every `##` section is one search result and is cut at 400 characters, so keep it shorter
  and understandable on its own.
- Name the fields the tools return (`p95_ms`, `oom_killed`) and the actions of the
  allowlist (`rollback_deploy`, `restart_pods`, `scale_replicas`, `no_action_monitor`).

After a change, refresh the embeddings (needs `GEMINI_API_KEY`; only changed sections are
sent):

```bash
uv run alembic upgrade head
uv run index-runbooks
```

Without an index the search falls back to matching keywords.
