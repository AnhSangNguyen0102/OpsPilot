# Slow or unreachable Redis cache

## Symptoms
High p95 on `inventory`, and on `orders` which waits for it. `get_dependency_metrics(inventory, redis)` shows a high `p95_ms` or `timeout_count`. The error rate stays low: inventory falls back to Postgres when the cache fails.

## Confirm
Redis p95 is far above its baseline while Postgres p95 is normal. CPU and memory of inventory are normal and there is no recent deploy. With Redis not answering, calls end at the 2 s client timeout.

## Action
`no_action_monitor`: restarting or rolling back inventory does not make Redis faster. Tell the owner of Redis; check its memory, slow log and the network path.
