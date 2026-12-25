# Container killed for memory (OOMKilled)

## Symptoms
Alert ShopLitePodRestarting. The container restarts with reason OOMKilled, exit code 137. `mem_pct` is close to 100 and `oom_killed` is true. Requests fail in short bursts while the pod restarts.

## Tell a leak from a low limit
Leak: memory climbs steadily with traffic, falls at the restart and climbs again; no recent deploy. Low limit: a recent rollout lists a changed memory limit, and new pods die within seconds of starting, before serving any request.

## Action
Leak: `restart_pods` buys time, then fix the code. Limit lowered by a release: `rollback_deploy` to the previous revision; a restart does not help, the new pod is killed again.
