# Short traffic spike without a fault (false alarm)

## Symptoms
`rps_peak` is several times `rps_avg` for a few minutes. p95 rises a little, `error_rate_pct` stays at 0. No Kubernetes warnings, no recent deploy, dependencies answer normally.

## Confirm
The latency falls back to the baseline when the traffic does. If errors appear, memory reaches its limit or latency stays high after the peak, it is a real incident: look for another cause.

## Action
`no_action_monitor`, reported as a false alarm. Consider more replicas only if such peaks are regular.
