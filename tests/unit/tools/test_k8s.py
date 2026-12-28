from datetime import timedelta
from typing import Any

import pytest

from opspilot.backends.base import DeployEvent, K8sEvent
from opspilot.tools.base import ToolContext, ToolInputError
from opspilot.tools.k8s import (
    K8sEventsArgs,
    RecentDeploysArgs,
    get_k8s_events,
    get_recent_deploys,
)
from tests.unit.tools.fakes import NOW, FakeBackend


def _event(name: str, reason: str, minutes_ago: int, kind: str = "Pod") -> K8sEvent:
    return K8sEvent(
        ts=NOW - timedelta(minutes=minutes_ago),
        kind=kind,
        name=name,
        reason=reason,
        message=f"{reason} of {name} " + "x" * 400,
        type="Warning",
        count=2,
        source="event",
    )


EVENTS = [
    _event("payments-5fd9-abc", "BackOff", 1),
    _event("payment-mock-56b4-xyz", "Unhealthy", 2),
    _event("payments", "ProgressDeadlineExceeded", 3, kind="Deployment"),
    _event("orders-57bb-123", "OOMKilled", 50),
]


def test_events_in_the_window_newest_first() -> None:
    result = get_k8s_events(ToolContext(FakeBackend(events=EVENTS)), K8sEventsArgs())

    assert result["total"] == 3
    assert [e["object"] for e in result["events"]] == [
        "Pod/payments-5fd9-abc",
        "Pod/payment-mock-56b4-xyz",
        "Deployment/payments",
    ]
    assert len(result["events"][0]["message"]) == 300


def test_events_of_one_service_do_not_mix_similar_names() -> None:
    result = get_k8s_events(
        ToolContext(FakeBackend(events=EVENTS)), K8sEventsArgs(service="payments", window_min=60)
    )

    assert [e["reason"] for e in result["events"]] == ["BackOff", "ProgressDeadlineExceeded"]
    assert result["note"] == "2 more events of other services; omit service to see them"


def test_no_events() -> None:
    result = get_k8s_events(ToolContext(FakeBackend()), K8sEventsArgs(service="orders"))

    assert (result["total"], result["events"]) == (0, [])


def test_namespace_outside_the_catalog_is_refused() -> None:
    with pytest.raises(ToolInputError, match="namespace 'kube-system' is not covered"):
        get_k8s_events(ToolContext(FakeBackend()), K8sEventsArgs(namespace="kube-system"))


def _deploy(**kw: Any) -> DeployEvent:
    base: dict[str, Any] = {
        "ts": NOW - timedelta(minutes=10),
        "deployment": "orders",
        "revision": 12,
        "image": "shoplite:dev",
        "env": {"SHOPLITE_INVENTORY_URL": "http://inventory-typo:8000", "LOG_LEVEL": "INFO"},
        "memory_limit": "48Mi",
        "previous_revision": 11,
        "previous_image": "shoplite:dev",
        "previous_env": {"SHOPLITE_INVENTORY_URL": "http://inventory:8000", "LOG_LEVEL": "INFO"},
        "previous_memory_limit": "192Mi",
        "replicas": 1,
        "desired_replicas": 1,
        "current": True,
    }
    return DeployEvent(**(base | kw))


def test_recent_deploys_show_what_changed() -> None:
    old_payments = _deploy(
        ts=NOW - timedelta(days=3),
        deployment="payments",
        revision=1,
        previous_revision=None,
        previous_image=None,
        previous_env=None,
        previous_memory_limit=None,
        desired_replicas=0,
        replicas=0,
    )
    backend = FakeBackend(deploys=[_deploy(), old_payments])

    result = get_recent_deploys(ToolContext(backend), RecentDeploysArgs())

    assert result["rollouts"] == [
        {
            "ts": (NOW - timedelta(minutes=10)).isoformat(),
            "deployment": "orders",
            "revision": 12,
            "old_image": "shoplite:dev",
            "new_image": "shoplite:dev",
            "other_changes": [
                "env SHOPLITE_INVENTORY_URL: 'http://inventory:8000' -> "
                "'http://inventory-typo:8000'",
                "memory limit: 192Mi -> 48Mi",
            ],
        }
    ]
    # Scaled to zero long ago: no rollout, but the current state shows it.
    assert result["note"] == "desired_replicas is 0, so nothing runs: payments"
    assert result["current"] == [
        {
            "deployment": "orders",
            "revision": 12,
            "image": "shoplite:dev",
            "desired_replicas": 1,
            "pods": 1,
        },
        {
            "deployment": "payments",
            "revision": 1,
            "image": "shoplite:dev",
            "desired_replicas": 0,
            "pods": 0,
        },
    ]


def test_no_rollout_in_the_window() -> None:
    backend = FakeBackend(deploys=[_deploy(ts=NOW - timedelta(days=2))])

    result = get_recent_deploys(ToolContext(backend), RecentDeploysArgs(window_min=30))

    assert result["rollouts"] == []
    assert result["note"] == "no new revision of any Deployment in the window"
    assert len(result["current"]) == 1
