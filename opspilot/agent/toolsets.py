"""The tools an investigation runs with, and the prompt lines that depend on them.

PARAMETERISED is the product. RAW_PROMQL is the ablation arm of task 6.1: the three metric
tools are replaced by one free-form query tool; everything else stays the same.
"""

from dataclasses import dataclass

from opspilot.tools import k8s, logs, runbooks
from opspilot.tools.base import Tool
from opspilot.tools.raw_promql import RAW_PROMQL as RAW_TOOL
from opspilot.tools.registry import ALL_TOOLS


@dataclass(frozen=True)
class Toolset:
    name: str
    tools: tuple[Tool, ...]
    # How the prompt names the golden signals and the dependency metrics.
    signals: str
    dependencies: str
    # Where the state of the last minutes is found.
    now: str
    pool_symptom: str
    # Extra section at the end of the prompt.
    notes: str = ""


PARAMETERISED = Toolset(
    name="parameterised",
    tools=tuple(ALL_TOOLS),
    signals="golden signals of the alerting service",
    dependencies="the metrics of its dependencies",
    now='state_now and the "now" fields (last 2 minutes)',
    pool_symptom="pool_exhausted_count",
)

_RAW_NOTES = """
# Querying metrics
You write the PromQL. Labels of the metrics:
- http_requests_total{namespace, service, route, method, status}
- http_request_duration_seconds_bucket{namespace, service, route, method, le}: seconds
- dependency_requests_total{namespace, service, target, outcome}
- dependency_request_duration_seconds_bucket{namespace, service, target, le}: seconds
- container_memory_working_set_bytes{namespace, pod, container}: bytes; container is the \
service name
- container_cpu_usage_seconds_total{namespace, pod, container}
- kube_pod_container_resource_limits{namespace, pod, container, resource}
- kube_pod_container_status_restarts_total{namespace, pod, container}
- kube_pod_container_status_last_terminated_reason{namespace, pod, container, reason}
- kube_pod_container_status_ready{namespace, pod, container}
To cite a value, use series[0].last, .min, .max or .avg as metric_or_field and "" as unit."""

RAW_PROMQL = Toolset(
    name="raw-promql",
    tools=(RAW_TOOL, *logs.TOOLS, *k8s.TOOLS, *runbooks.TOOLS),
    signals="traffic, 5xx share and p95 latency of the alerting service",
    dependencies="latency and outcomes of its dependency calls",
    now='"last" of a query with a short rate window such as [2m]',
    pool_symptom='outcome="pool_timeout"',
    notes=_RAW_NOTES,
)
