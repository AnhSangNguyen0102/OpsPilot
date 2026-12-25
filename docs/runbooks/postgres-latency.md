# Slow PostgreSQL

## Symptoms
p95 rises on `orders` and `inventory` at the same time, because both store data in Postgres. `get_dependency_metrics` shows a high `p95_ms` for target postgres from both services.

## Tell it from pool exhaustion
Slow database: every query is slow and `pool_exhausted_count` is 0 or low, for all callers. Exhausted pool: only one service suffers and its log says QueuePool limit reached, while the other service's queries stay fast.

## Action
`no_action_monitor`: the cause is outside the Deployments. Look for long transactions, locks, disk latency or a missing index with the database owner.
