# External payment provider slow or not answering

## Symptoms
p95 of `payments` and of `orders` rises together. `get_dependency_metrics(payments, payment-provider)` shows a high `p95_ms` or `timeout_count`; when the provider does not answer, payments returns 504 after 5 s and orders fails too.

## Confirm
payments itself is healthy: normal CPU and memory, no deploy, no exception other than the timeout. Only calls to the provider are slow.

## Action
`no_action_monitor`: the provider is outside our control and a rollback changes nothing. Check its status page, contact its support and tell customers that payment is delayed.
