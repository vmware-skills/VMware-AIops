"""Image pre-staging: preview first, stage only the cluster's committed image.

Staging downloads a payload; it does not change desired state or reboot. The
tests pin the two things that make it safe to offer: it refuses anything that is
not the current desired image, and a task id is not reported as success.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from vmware_aiops.ops import lcm_common, lcm_stage
from vmware_aiops.ops.gate import GateRefusedError
from vmware_aiops.ops.lcm_common import LcmError

CLUSTER = "cls01"
CLUSTER_ID = "domain-c49"
IMAGE = "8.0.3-0.35.24280767"


def _host(name="esx-01", version="8.0.3", build="24022510"):
    return SimpleNamespace(
        name=name,
        _moId=f"host-{name}",
        config=SimpleNamespace(product=SimpleNamespace(version=version, build=build)),
        runtime=SimpleNamespace(inMaintenanceMode=False),
        vm=[],
    )


def _cluster(hosts=()):
    return SimpleNamespace(name=CLUSTER, _moId=CLUSTER_ID, host=list(hosts))


@pytest.fixture
def wired(monkeypatch):
    def _wire(cluster, *, enabled=True, desired=IMAGE):
        monkeypatch.setattr(lcm_common, "find_cluster_by_name", lambda si, n: cluster)
        monkeypatch.setattr(
            lcm_stage, "_enablement", lambda rest, cid: {"enabled": enabled}
        )
        if desired is not None:
            monkeypatch.setattr(
                lcm_stage,
                "_software",
                lambda rest, cid: {"base_image": {"version": desired}},
            )
        return lcm_stage.measure_stage(
            object(), object(), cluster_name=cluster.name, image_version=IMAGE
        )

    return _wire


def _radius(**overrides):
    data = {
        "cluster": CLUSTER,
        "cluster_id": CLUSTER_ID,
        "target_image": IMAGE,
        "desired_image": IMAGE,
        "image_mode": True,
        "host_count": 1,
        "hosts": [{"name": "esx-01", "host_id": "host-101"}],
        "blockers": [],
        "unmeasured": [],
    }
    data.update(overrides)
    return data


# -- measurement -----------------------------------------------------------


def test_an_image_managed_cluster_with_the_committed_image_is_stageable(wired):
    out = wired(_cluster(hosts=[_host()]))

    assert out["blockers"] == []
    assert out["unmeasured"] == []
    assert out["desired_image"] == IMAGE


def test_a_baseline_cluster_is_blocked(wired):
    out = wired(_cluster(hosts=[_host()]), enabled=False)

    assert any("not managed by a single image" in b for b in out["blockers"])


def test_staging_an_image_the_cluster_has_not_committed_is_blocked(wired):
    out = wired(_cluster(hosts=[_host()]), desired="8.0.3-0.35.24022510")

    assert any("desired image is 8.0.3-0.35.24022510" in b for b in out["blockers"])


def test_an_unreadable_desired_image_is_listed_once(wired, monkeypatch):
    """The read helper already records the field; the caller must not add it again."""
    from vmware_aiops.rest.client import RestNotReadyError

    def busy(_rest, _cid):
        raise RestNotReadyError("vCenter is busy")

    monkeypatch.setattr(lcm_stage, "_software", busy)

    out = wired(_cluster(hosts=[_host()]), desired=None)

    assert out["unmeasured"].count("desired_image") == 1
    assert out["desired_image"] is None


def test_an_unreadable_desired_image_is_unmeasured(wired, monkeypatch):
    monkeypatch.setattr(lcm_stage, "_software", lambda rest, cid: {})

    out = wired(_cluster(hosts=[_host()]), desired=None)

    assert "desired_image" in out["unmeasured"]


def test_a_cluster_without_hosts_has_nothing_to_stage_onto(wired):
    out = wired(_cluster())

    assert any("has no hosts" in b for b in out["blockers"])


def test_a_cluster_whose_hosts_are_all_at_target_is_blocked(wired):
    out = wired(_cluster(hosts=[_host(version="8.0.3", build="24280767")]))

    assert any("nothing to stage" in b for b in out["blockers"])


# -- execution -------------------------------------------------------------


class _Writes:
    def __init__(self):
        self.calls = []
        self.returns = {"stage": "stage-1"}
        self.errors: dict[str, Exception] = {}

    def make(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            failure = self.errors.get(name)
            if failure is not None:
                raise failure
            return self.returns.get(name)

        return call

    def names(self):
        return [name for name, _, _ in self.calls]


@pytest.fixture
def writes(monkeypatch):
    """Execution doubles: the default measurement plus recorded stage calls."""
    monkeypatch.setattr(
        lcm_stage, "measure_stage", lambda *a, **k: copy.deepcopy(_radius())
    )
    w = _Writes()
    monkeypatch.setattr(lcm_stage, "_stage_software", w.make("stage"))
    return w


def _patch_measure(monkeypatch, **overrides):
    monkeypatch.setattr(
        lcm_stage, "measure_stage", lambda *a, **k: copy.deepcopy(_radius(**overrides))
    )


def test_a_preview_never_starts_a_task(writes):
    out = lcm_stage.push_upgrade_image(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE
    )

    assert out["action"] == "preview"
    assert out["blast_radius"]["desired_image"] == IMAGE
    assert writes.names() == []


def test_a_blocker_refuses_before_staging(writes, monkeypatch):
    _patch_measure(monkeypatch, blockers=["not the committed image"])

    with pytest.raises(GateRefusedError):
        lcm_stage.push_upgrade_image(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE, confirm=True
        )

    assert writes.names() == []


def test_an_unmeasured_field_refuses_before_staging(writes, monkeypatch):
    _patch_measure(monkeypatch, unmeasured=["desired_image"])

    with pytest.raises(GateRefusedError):
        lcm_stage.push_upgrade_image(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE, confirm=True
        )

    assert writes.names() == []


def test_an_empty_host_list_is_refused_not_read_as_all_hosts(writes):
    out = lcm_stage.push_upgrade_image(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE, hosts=[]
    )

    assert any("empty list" in b for b in out["blast_radius"]["blockers"])
    assert writes.names() == []


def test_a_host_id_outside_the_cluster_is_refused(writes):
    out = lcm_stage.push_upgrade_image(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE, hosts=["host-999"]
    )

    assert any("not members of the cluster" in b for b in out["blast_radius"]["blockers"])
    assert writes.names() == []


def test_host_ids_that_cannot_be_read_are_unmeasured(writes, monkeypatch):
    _patch_measure(monkeypatch, hosts=[{"name": "esx-01", "host_id": None}])

    out = lcm_stage.push_upgrade_image(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE, hosts=["host-101"]
    )

    assert "host_ids" in out["blast_radius"]["unmeasured"]
    assert writes.names() == []


def test_an_unreadable_host_list_does_not_call_requested_ids_foreign(writes, monkeypatch):
    """Cannot read the members is not evidence that the ids belong elsewhere."""
    _patch_measure(monkeypatch, hosts=[], host_count=None)

    out = lcm_stage.push_upgrade_image(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE, hosts=["host-101"]
    )

    assert "host_ids" in out["blast_radius"]["unmeasured"]
    assert out["blast_radius"]["blockers"] == []
    assert writes.names() == []


def test_a_stage_is_reported_as_a_started_task_not_as_cached(writes):
    result = lcm_stage.push_upgrade_image(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
        confirm=True, hosts=["host-101"],
    )

    assert result["action"] == "stage_started"
    assert result["stage_task"] == "stage-1"
    assert "was not waited on" in result["note"]
    assert "not that an upgrade happened" in result["note"]
    assert writes.names() == ["stage"]


def test_a_stage_without_a_task_id_is_not_reported_as_started(writes):
    writes.returns["stage"] = None

    with pytest.raises(LcmError) as caught:
        lcm_stage.push_upgrade_image(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE, confirm=True
        )

    assert "did not return a task id" in str(caught.value)
