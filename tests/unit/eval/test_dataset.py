from datetime import timedelta
from pathlib import Path

from eval.dataset import label_problems, load_labels, snapshot_problems
from eval.record import keep_deploys, keep_events
from opspilot.backends.base import K8sEvent
from tests.unit.eval.factory import ALERT_AT, START, deploy, requests, write


def test_the_committed_labels_are_consistent() -> None:
    labels = load_labels()

    assert label_problems() == []
    assert 30 <= len(labels) <= 40
    # Every category in both splits, so dev can stand for test.
    for split in ("dev", "test"):
        assert len({label.category for label in labels if label.split == split}) == 6


def test_snapshots_and_labels_must_match(tmp_path: Path) -> None:
    labels, snapshots = tmp_path / "labels", tmp_path / "snapshots"
    labels.mkdir()
    (labels / "a.yaml").touch()
    (labels / "b.yaml").touch()
    write(snapshots / "b.sqlite", requests("orders"))
    write(snapshots / "c.sqlite", requests("orders"))

    problems = snapshot_problems(labels, snapshots)

    assert "a: no snapshot" in problems
    assert "c: snapshot without a label" in problems
    assert "b: no samples of container_memory_working_set_bytes" in problems


def test_the_reset_before_a_case_leaves_no_trace() -> None:
    before = {"previous_image": "shoplite:broken", "previous_revision": 1}
    reset = deploy("orders", ts=START - timedelta(minutes=1), revision=2, **before)
    broken = deploy("orders", ts=START - timedelta(minutes=9), current=False)
    fault = deploy("payments", ts=START + timedelta(minutes=15), revision=5, **before)

    kept = keep_deploys([reset, broken, fault], START)

    assert [d.deployment for d in kept] == ["orders", "payments"]
    assert kept[0].ts < START - timedelta(hours=23)
    assert (kept[0].previous_image, kept[1].previous_image) == (None, "shoplite:broken")


def test_events_are_cut_to_the_recording() -> None:
    def event(ts: object) -> K8sEvent:
        fields = {"kind": "Pod", "name": "p", "reason": "r", "message": "", "type": "Warning"}
        return K8sEvent.model_validate({"ts": ts, "count": 1, "source": "event", **fields})

    late, early = event(ALERT_AT + timedelta(seconds=9)), event(START - timedelta(seconds=1))

    assert [e.ts for e in keep_events([late, early], START, ALERT_AT)] == [ALERT_AT]
