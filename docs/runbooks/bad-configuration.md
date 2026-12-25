# Release with a wrong environment variable

## Symptoms
A service starts to fail right after a rollout although the image did not change. Calls to one dependency fail at once with name resolution or connection errors; that dependency itself is healthy and gets no traffic from the service.

## Confirm
`other_changes` of the rollout in `get_recent_deploys` lists the changed variable, for example an inventory URL with a host that does not exist. The time of the rollout matches the start of the errors.

## Action
`rollback_deploy` to the previous revision restores the old value. Restarting pods keeps the wrong value and does not help.
