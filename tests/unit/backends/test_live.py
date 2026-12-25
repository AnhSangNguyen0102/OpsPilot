from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as NS
from typing import Any

import httpx
import pytest
from kubernetes import client as k8s

from opspilot.backends.base import BackendError, BackendTimeout
from opspilot.backends.live import LiveBackend

T0 = datetime(2026, 12, 22, 8, 0, tzinfo=UTC)
Handler = Callable[[httpx.Request], httpx.Response]


def _client(handler: Handler) -> httpx.Client:
    return httpx.Client(base_url="http://source", transport=httpx.MockTransport(handler))


def _backend(prometheus: Handler | None = None, loki: Handler | None = None) -> LiveBackend:
    def unused(_: httpx.Request) -> httpx.Response:
        raise AssertionError("unexpected call")

    return LiveBackend(
        prometheus=_client(prometheus or unused),
        loki=_client(loki or unused),
        api=k8s.ApiClient(k8s.Configuration()),
    )


def _ok(data: dict[str, Any]) -> httpx.Response:
    return httpx.Response(200, json={"status": "success", "data": data})


def test_query_range_parses_a_matrix_and_drops_nan() -> None:
    seen: list[httpx.Request] = []

    def prometheus(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        t = T0.timestamp()
        return _ok(
            {
                "resultType": "matrix",
                "result": [
                    {
                        "metric": {"service": "orders"},
                        "values": [[t, "1.5"], [t + 15, "NaN"], [t + 30, "2"]],
                    }
                ],
            }
        )

    [series] = _backend(prometheus=prometheus).query_range(
        "up", T0, T0 + timedelta(minutes=1), "15s"
    )

    assert series.labels == {"service": "orders"}
    assert series.points == [(T0, 1.5), (T0 + timedelta(seconds=30), 2.0)]
    params = seen[0].url.params
    assert seen[0].url.path == "/api/v1/query_range"
    assert (params["query"], params["step"]) == ("up", "15s")
    assert float(params["start"]) == T0.timestamp()


def test_query_range_reports_a_promql_error() -> None:
    def prometheus(_: httpx.Request) -> httpx.Response:
        body = {"status": "error", "errorType": "bad_data", "error": "parse error"}
        return httpx.Response(400, json=body)

    with pytest.raises(BackendError, match="Prometheus returned 400: parse error"):
        _backend(prometheus=prometheus).query_range("sum(", T0, T0)


def test_timeout_becomes_backend_timeout() -> None:
    def prometheus(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(BackendTimeout):
        _backend(prometheus=prometheus).query_range("up", T0, T0)


def test_unreachable_source_becomes_backend_error() -> None:
    def loki(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(BackendError, match="Loki unreachable"):
        _backend(loki=loki).query_logs('{app="orders"}', T0, T0)


def test_query_logs_merges_streams_newest_first() -> None:
    def ns(minutes: int) -> str:
        return str(int((T0 + timedelta(minutes=minutes)).timestamp() * 1e9))

    def loki(request: httpx.Request) -> httpx.Response:
        assert request.url.params["direction"] == "backward"
        return _ok(
            {
                "resultType": "streams",
                "result": [
                    {"stream": {"pod": "a"}, "values": [[ns(3), "a3"], [ns(1), "a1"]]},
                    {"stream": {"pod": "b"}, "values": [[ns(2), "b2"]]},
                ],
            }
        )

    lines = _backend(loki=loki).query_logs('{app="orders"}', T0, T0 + timedelta(minutes=5))

    assert [line.line for line in lines] == ["a3", "b2", "a1"]
    assert lines[1].labels == {"pod": "b"}


def test_query_logs_pages_without_losing_or_repeating_lines() -> None:
    """Large results are read in pages: Loki hangs on messages above 4 MiB."""
    base = int(T0.timestamp()) * 10**9
    # 450 lines, three per timestamp, so that page borders fall inside a timestamp.
    stored = [(base + (i // 3) * 10**9, f"line {i}") for i in range(450)]
    limits: list[int] = []

    def loki(request: httpx.Request) -> httpx.Response:
        params = request.url.params
        limits.append(int(params["limit"]))
        hits = [x for x in stored if int(params["start"]) <= x[0] < int(params["end"])]
        hits = sorted(hits, reverse=True)[: limits[-1]]
        values = [[str(ns), line] for ns, line in hits]
        return _ok({"resultType": "streams", "result": [{"stream": {}, "values": values}]})

    lines = _backend(loki=loki).query_logs("{}", T0, T0 + timedelta(hours=1), limit=1000)

    assert sorted(line.line for line in lines) == sorted(line for _, line in stored)
    assert max(limits) == 200
    assert [x.ts for x in lines] == sorted((x.ts for x in lines), reverse=True)
    assert len(_backend(loki=loki).query_logs("{}", T0, T0 + timedelta(hours=1), limit=250)) == 250


def _container_status(**kw: Any) -> NS:
    base: dict[str, Any] = {
        "name": "inventory",
        "restart_count": 3,
        "last_state": NS(terminated=None),
        "state": NS(waiting=None),
    }
    return NS(**(base | kw))


def _pod(name: str, *statuses: NS) -> NS:
    return NS(metadata=NS(name=name), status=NS(container_statuses=list(statuses)))


def test_k8s_events_include_container_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    backend = _backend()
    monkeypatch.setattr(backend, "now", lambda: T0 + timedelta(minutes=10))
    warning = NS(
        last_timestamp=T0 + timedelta(minutes=2),
        event_time=None,
        metadata=NS(creation_timestamp=T0),
        involved_object=NS(kind="Pod", name="orders-1"),
        reason="BackOff",
        message="Back-off restarting failed container\n",
        count=4,
    )
    stale = NS(
        last_timestamp=T0 - timedelta(hours=1),
        event_time=None,
        metadata=NS(creation_timestamp=T0),
        involved_object=NS(kind="Pod", name="old"),
        reason="Unhealthy",
        message="",
        count=1,
    )
    oom = _container_status(
        last_state=NS(
            terminated=NS(reason="OOMKilled", exit_code=137, finished_at=T0 + timedelta(minutes=5))
        ),
        state=NS(waiting=NS(reason="CrashLoopBackOff", message="back-off 40s")),
    )
    healthy = _container_status(name="payments", restart_count=0)
    backend._core = NS(  # type: ignore[assignment]
        list_namespaced_event=lambda ns, **kw: NS(items=[warning, stale]),
        list_namespaced_pod=lambda ns, **kw: NS(
            items=[_pod("inventory-1", oom), _pod("payments-1", healthy)]
        ),
    )

    events = backend.k8s_events("shoplite", since=T0)

    assert [(e.reason, e.name, e.source) for e in events] == [
        ("CrashLoopBackOff", "inventory-1", "pod_status"),
        ("OOMKilled", "inventory-1", "pod_status"),
        ("BackOff", "orders-1", "event"),
    ]
    assert (
        events[1].message == "container inventory terminated with exit code 137; 3 restarts so far"
    )
    assert events[2].message == "Back-off restarting failed container"
    assert events[2].count == 4


def _replica_set(
    deployment: str,
    revision: int,
    image: str,
    created: datetime,
    pods: int,
    memory: str = "128Mi",
    name: str | None = None,
    history: str | None = None,
    touched: datetime | None = None,
) -> NS:
    container = NS(
        name=deployment,
        image=image,
        env=[NS(name="LOG_LEVEL", value="INFO"), NS(name="SECRET", value=None)],
        resources=NS(limits={"memory": memory}),
    )
    annotations = {"deployment.kubernetes.io/revision": str(revision)}
    if history is not None:
        annotations["deployment.kubernetes.io/revision-history"] = history
    managed = [NS(time=created, subresource="status")]
    if touched is not None:
        managed.append(NS(time=touched, subresource=None))
    return NS(
        metadata=NS(
            name=name or f"{deployment}-rs{revision}",
            owner_references=[NS(kind="Deployment", name=deployment)],
            annotations=annotations,
            creation_timestamp=created,
            managed_fields=managed,
        ),
        spec=NS(template=NS(spec=NS(containers=[container]))),
        status=NS(replicas=pods),
    )


def test_deploy_history_links_each_revision_to_the_previous() -> None:
    backend = _backend()
    deployment = NS(
        metadata=NS(name="orders", annotations={"deployment.kubernetes.io/revision": "3"}),
        spec=NS(replicas=1),
    )
    replica_sets = [
        _replica_set("orders", 3, "shoplite:bad", T0 + timedelta(minutes=5), 1, memory="48Mi"),
        _replica_set("orders", 1, "shoplite:v1", T0 - timedelta(days=2), 0),
        _replica_set("orders", 2, "shoplite:v2", T0 - timedelta(days=1), 0),
    ]
    backend._apps = NS(  # type: ignore[assignment]
        list_namespaced_deployment=lambda ns, **kw: NS(items=[deployment]),
        list_namespaced_replica_set=lambda ns, **kw: NS(items=replica_sets),
    )
    backend._core = NS(list_namespaced_event=lambda ns, **kw: NS(items=[]))  # type: ignore[assignment]

    [latest, before] = backend.deploy_history("shoplite", since=T0 - timedelta(days=1, hours=1))

    assert (latest.revision, latest.image, latest.previous_image) == (
        3,
        "shoplite:bad",
        "shoplite:v2",
    )
    assert (latest.current, latest.replicas, latest.desired_replicas) == (True, 1, 1)
    assert latest.env == {"LOG_LEVEL": "INFO"}
    assert (latest.memory_limit, latest.previous_memory_limit) == ("48Mi", "128Mi")
    assert latest.previous_env == {"LOG_LEVEL": "INFO"}
    assert (before.revision, before.previous_revision, before.current) == (2, 1, False)
    assert before.desired_replicas is None


def test_deploy_history_always_includes_the_current_revision() -> None:
    backend = _backend()
    scaled_to_zero = NS(
        metadata=NS(name="payments", annotations={"deployment.kubernetes.io/revision": "1"}),
        spec=NS(replicas=0),
    )
    backend._apps = NS(  # type: ignore[assignment]
        list_namespaced_deployment=lambda ns, **kw: NS(items=[scaled_to_zero]),
        list_namespaced_replica_set=lambda ns, **kw: NS(
            items=[_replica_set("payments", 1, "shoplite:v1", T0 - timedelta(days=3), 0)]
        ),
    )
    backend._core = NS(list_namespaced_event=lambda ns, **kw: NS(items=[]))  # type: ignore[assignment]

    [only] = backend.deploy_history("shoplite", since=T0)

    assert (only.revision, only.current, only.desired_replicas, only.previous_image) == (
        1,
        True,
        0,
        None,
    )


def _scaling_event(message: str, at: datetime) -> NS:
    return NS(
        message=message, last_timestamp=at, event_time=None, metadata=NS(creation_timestamp=at)
    )


def test_reused_replica_set_is_dated_by_its_latest_scale_up() -> None:
    """The same bad release applied again reuses its old ReplicaSet (and creationTimestamp)."""
    backend = _backend()
    deployment = NS(
        metadata=NS(name="orders", annotations={"deployment.kubernetes.io/revision": "13"}),
        spec=NS(replicas=1),
    )
    old_good = _replica_set(
        "orders",
        12,
        "shoplite:dev",
        T0 - timedelta(days=4),
        0,
        name="orders-good",
        history="6,8,10",
    )
    bad = _replica_set(
        "orders",
        13,
        "shoplite:dev",
        T0 - timedelta(days=4),
        1,
        name="orders-bad",
        history="9,11",
        touched=T0 + timedelta(minutes=9),
    )
    backend._apps = NS(  # type: ignore[assignment]
        list_namespaced_deployment=lambda ns, **kw: NS(items=[deployment]),
        list_namespaced_replica_set=lambda ns, **kw: NS(items=[old_good, bad]),
    )
    seen: dict[str, str] = {}

    def events(ns: str, **kw: str) -> NS:
        seen.update(kw)
        return NS(
            items=[
                _scaling_event(
                    "Scaled up replica set orders-bad from 0 to 1", T0 + timedelta(minutes=5)
                ),
                _scaling_event(
                    "Scaled down replica set orders-good from 1 to 0", T0 + timedelta(minutes=6)
                ),
                _scaling_event("Scaled up replica set orders-bad to 1", T0 + timedelta(minutes=2)),
            ]
        )

    backend._core = NS(list_namespaced_event=events)  # type: ignore[assignment]

    history = backend.deploy_history("shoplite", since=T0)

    assert seen["field_selector"] == "reason=ScalingReplicaSet"
    assert [(d.revision, d.ts) for d in history] == [(13, T0 + timedelta(minutes=5))]


def test_reused_replica_set_without_event_falls_back_to_managed_fields() -> None:
    backend = _backend()
    deployment = NS(
        metadata=NS(name="orders", annotations={"deployment.kubernetes.io/revision": "13"}),
        spec=NS(replicas=1),
    )
    bad = _replica_set(
        "orders",
        13,
        "shoplite:dev",
        T0 - timedelta(days=4),
        1,
        history="9,11",
        touched=T0 + timedelta(minutes=9),
    )
    never_reused = _replica_set(
        "orders", 12, "shoplite:dev", T0 - timedelta(days=5), 0, touched=T0 + timedelta(minutes=8)
    )
    backend._apps = NS(  # type: ignore[assignment]
        list_namespaced_deployment=lambda ns, **kw: NS(items=[deployment]),
        list_namespaced_replica_set=lambda ns, **kw: NS(items=[never_reused, bad]),
    )
    backend._core = NS(list_namespaced_event=lambda ns, **kw: NS(items=[]))  # type: ignore[assignment]

    history = backend.deploy_history("shoplite", since=T0)

    # A scale-down touches a ReplicaSet too, but only a reused one is dated that way.
    assert [(d.revision, d.ts) for d in history] == [(13, T0 + timedelta(minutes=9))]


def test_previous_release_is_found_after_a_rollback_renumbered_it() -> None:
    """Good release 18 became 20 on rollback; 19 must be compared with it, not with 15."""
    backend = _backend()
    deployment = NS(
        metadata=NS(name="orders", annotations={"deployment.kubernetes.io/revision": "20"}),
        spec=NS(replicas=1),
    )
    replica_sets = [
        _replica_set("orders", 15, "shoplite:other", T0, 0, memory="64Mi", history="9,13"),
        _replica_set("orders", 19, "shoplite:bad", T0, 0, history="7,11,17"),
        _replica_set("orders", 20, "shoplite:good", T0, 1, history="6,8,10,12,14,16,18"),
    ]
    backend._apps = NS(  # type: ignore[assignment]
        list_namespaced_deployment=lambda ns, **kw: NS(items=[deployment]),
        list_namespaced_replica_set=lambda ns, **kw: NS(items=replica_sets),
    )
    backend._core = NS(list_namespaced_event=lambda ns, **kw: NS(items=[]))  # type: ignore[assignment]

    by_revision = {d.revision: d for d in backend.deploy_history("shoplite", since=T0)}

    bad, rollback = by_revision[19], by_revision[20]
    assert (bad.previous_revision, bad.previous_image) == (18, "shoplite:good")
    assert bad.previous_memory_limit == "128Mi"
    assert (rollback.previous_revision, rollback.previous_image) == (19, "shoplite:bad")
