# Service scaled to zero or without ready pods

## Symptoms
Callers of the service get timeouts or 502/504, and the service itself reports no requests at all. `get_recent_deploys` shows `desired_replicas` 0 in `current`; there is no new revision, because scaling does not create one.

## Confirm
`ready_containers` is 0 and there are no crash or image events: nothing is broken, the pods were removed.

## Action
`scale_replicas` back to the usual count (1 to 5). If pods are wanted but not ready, look at their events instead: scaling does not repair a crashing pod.
