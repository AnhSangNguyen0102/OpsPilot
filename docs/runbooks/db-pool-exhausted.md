# Database connection pool exhausted

## Symptoms
High p95 or 5xx on one service while its CPU is low. Error logs contain "QueuePool limit of size ... reached, connection timed out". `pool_exhausted_count` for target postgres is above 0.

## Confirm
Other services reach the same Postgres quickly, so the database is healthy. Requests wait for a free connection because connections are held too long or the pool was made too small.

## Action
`restart_pods` releases the held connections. If a recent release changed the pool size or added a slow transaction, use `rollback_deploy` instead.
