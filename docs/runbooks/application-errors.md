# HTTP 500 or slowness from a service's own code

## Symptoms
Alert ShopLiteHighErrorRate. `error_rate_pct` is high and the error log shows an exception such as ZeroDivisionError. Or p95 is high while every dependency of the service is fast: the time is spent in the handler.

## Find the service at fault
Follow the calls: `orders` answers 502 when `payments` or `inventory` fails. The service whose own log has the exception, and whose dependencies are healthy, is the cause; its callers only pass the failure on.

## Action
`rollback_deploy` to the last good revision. A restart does not remove a bug.
