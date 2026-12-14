"""The write path: refuse before side effects, and never read a task id as success.

These tests are about *ordering* as much as results. Each refusal test asserts
that the call it refused happened before any POST/PUT that changes something,
because "it raised an error" is compatible with "it already committed".
"""

from __future__ import annotations

import copy

import pytest

from vmware_aiops.ops import lcm_mgmt
from vmware_aiops.ops.gate import GateRefusedError
from vmware_aiops.ops.lcm_common import LcmError
from vmware_aiops.rest.client import (
    RestAuthError,
    RestConflictError,
    RestError,
    RestNotReadyError,
)

CLUSTER = "cls01"
CLUSTER_ID = "domain-c49"
IMAGE = "8.0.3-0.35.24280767"


def _readiness(**overrides):
    data = {
        "cluster": CLUSTER,
        "cluster_id": CLUSTER_ID,
        "target_image": IMAGE,
        "image_mode": True,
        "all_at_target": False,
        "blockers": [],
        "unmeasured": [],
        "hosts": [{"name": "esx-01", "host_id": "host-101"}],
    }
    data.update(overrides)
    return data


class _Writes:
    """Records the write wrappers in call order; every call is a side effect.

    Returning ids and raising failures are configured per wrapper rather than
    monkeypatched again in each test: patching over the recorder would silently
    remove the very call the test is about to assert on.
    """

    def __init__(self):
        self.calls: list[tuple[str, tuple, dict]] = []
        self.returns: dict[str, object] = {
            "create_draft": "d-1",
            "validate_draft": "validate-1",
            "scan_draft": "scan-1",
            "commit_draft": "commit-task-1",
            "apply_software": "apply-1",
        }
        self.errors: dict[str, Exception] = {}

    def make(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            failure = self.errors.get(name)
            if failure is not None:
                raise failure
            return self.returns.get(name)

        return call

    def names(self) -> list[str]:
        return [c[0] for c in self.calls]


@pytest.fixture
def writes(monkeypatch):
    w = _Writes()
    for name in (
        "create_draft", "set_base_image", "validate_draft", "scan_draft",
        "commit_draft", "delete_draft", "apply_software",
    ):
        monkeypatch.setattr(lcm_mgmt, f"_{name}", w.make(name))
    return w


@pytest.fixture(autouse=True)
def _measure(monkeypatch):
    monkeypatch.setattr(
        lcm_mgmt, "measure_upgrade_readiness", lambda **kw: copy.deepcopy(_readiness())
    )


def _patch_measure(monkeypatch, **overrides):
    monkeypatch.setattr(
        lcm_mgmt,
        "measure_upgrade_readiness",
        lambda **kw: copy.deepcopy(_readiness(**overrides)),
    )


# -- prepare ---------------------------------------------------------------


def test_prepare_refuses_a_blocked_cluster_before_creating_a_draft(writes, monkeypatch):
    _patch_measure(monkeypatch, blockers=["Cluster 'cls01' has no hosts."])

    with pytest.raises(GateRefusedError):
        lcm_mgmt.prepare_upgrade(object(), object(), cluster_name=CLUSTER, image_version=IMAGE)

    assert writes.names() == []


def test_prepare_refuses_an_unmeasured_cluster_before_creating_a_draft(writes, monkeypatch):
    _patch_measure(monkeypatch, unmeasured=["host_vms"])

    with pytest.raises(GateRefusedError):
        lcm_mgmt.prepare_upgrade(object(), object(), cluster_name=CLUSTER, image_version=IMAGE)

    assert writes.names() == []


def test_prepare_is_a_noop_when_every_host_is_already_at_the_target(writes, monkeypatch):
    _patch_measure(monkeypatch, all_at_target=True)

    result = lcm_mgmt.prepare_upgrade(object(), object(), cluster_name=CLUSTER, image_version=IMAGE)

    assert result["action"] == "noop"
    assert writes.names() == []


def test_prepare_creates_edits_validates_and_scans_in_that_order(writes):
    result = lcm_mgmt.prepare_upgrade(object(), object(), cluster_name=CLUSTER, image_version=IMAGE)

    assert result["draft"] == "d-1"
    assert result["scan_task"] == "scan-1"
    assert writes.names() == ["create_draft", "set_base_image", "validate_draft", "scan_draft"]
    assert writes.calls[1][1][1:] == (CLUSTER_ID, "d-1", IMAGE)


def test_a_failure_after_the_draft_exists_deletes_it(writes):
    writes.errors["set_base_image"] = RestError("vCenter said no")

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.prepare_upgrade(object(), object(), cluster_name=CLUSTER, image_version=IMAGE)

    assert "deleted" in str(caught.value)
    assert writes.names()[-1] == "delete_draft"
    assert writes.calls[-1][1][1:] == (CLUSTER_ID, "d-1")


def test_a_draft_that_cannot_be_deleted_is_reported(writes):
    writes.errors["set_base_image"] = RestError("vCenter said no")
    writes.errors["delete_draft"] = RestError("also no")

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.prepare_upgrade(object(), object(), cluster_name=CLUSTER, image_version=IMAGE)

    assert "could NOT be deleted" in str(caught.value)


def test_a_draft_without_a_task_id_is_not_reported_as_prepared(writes):
    writes.returns["validate_draft"] = None

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.prepare_upgrade(object(), object(), cluster_name=CLUSTER, image_version=IMAGE)

    assert "deleted" in str(caught.value)
    assert writes.names()[-1] == "delete_draft"


# -- apply: preview and refuse before writes -------------------------------


@pytest.fixture
def drafts(monkeypatch):
    rows = [{"draft": "d-1"}]
    monkeypatch.setattr(lcm_mgmt, "_list_drafts", lambda *a: rows)
    monkeypatch.setattr(
        lcm_mgmt, "_get_draft", lambda *a: {"software": {"base_image": {"version": IMAGE}}}
    )
    return rows


def test_a_preview_never_reaches_scan_commit_or_apply(writes, drafts):
    result = lcm_mgmt.apply_upgrade(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE, confirm=False
    )

    assert result["action"] == "preview"
    assert writes.names() == []


def test_confirm_without_the_eula_never_commits(writes, drafts):
    with pytest.raises(GateRefusedError) as caught:
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=False,
        )

    assert "accept_eula" in str(caught.value)
    assert writes.names() == []


def test_a_blocker_refuses_before_scan(writes, drafts, monkeypatch):
    _patch_measure(monkeypatch, blockers=["DRS is disabled and 2 VM(s) are powered on."])

    with pytest.raises(GateRefusedError):
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert writes.names() == []


def test_an_unmeasured_field_refuses_before_scan(writes, drafts, monkeypatch):
    _patch_measure(monkeypatch, unmeasured=["host_power_states"])

    with pytest.raises(GateRefusedError):
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert writes.names() == []


def test_no_draft_is_a_blocker_not_a_new_draft(writes, monkeypatch):
    monkeypatch.setattr(lcm_mgmt, "_list_drafts", lambda *a: [])

    result = lcm_mgmt.apply_upgrade(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE, confirm=False
    )

    assert "No draft exists" in " ".join(result["blast_radius"]["blockers"])
    assert writes.names() == []


def test_two_drafts_are_refused_as_ambiguous(writes, monkeypatch):
    monkeypatch.setattr(lcm_mgmt, "_list_drafts", lambda *a: [{"draft": "d-1"}, {"draft": "d-2"}])

    result = lcm_mgmt.apply_upgrade(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE, confirm=False
    )

    assert "more than one draft" in " ".join(result["blast_radius"]["blockers"])


def test_a_missing_draft_image_is_unmeasured_and_refuses(writes, monkeypatch):
    monkeypatch.setattr(lcm_mgmt, "_list_drafts", lambda *a: [{"draft": "d-1"}])
    monkeypatch.setattr(lcm_mgmt, "_get_draft", lambda *a: {})

    with pytest.raises(GateRefusedError) as caught:
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert "draft_image" in str(caught.value)
    assert writes.names() == []


def test_a_draft_targeting_another_image_refuses(writes, monkeypatch):
    monkeypatch.setattr(lcm_mgmt, "_list_drafts", lambda *a: [{"draft": "d-1"}])
    monkeypatch.setattr(
        lcm_mgmt, "_get_draft",
        lambda *a: {"software": {"base_image": {"version": "9.0.2-24500000"}}}
    )

    with pytest.raises(GateRefusedError) as caught:
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert "9.0.2-24500000" in str(caught.value)
    assert writes.names() == []


# -- apply: the happy path and task gates ----------------------------------


@pytest.fixture
def ordered(writes, drafts, monkeypatch):
    """Scan, commit and apply each return a task id; every task succeeds."""

    def get_task(_rest, task_id):
        result = {"issues": []} if task_id == "scan-1" else {"commit": "c-1"}
        return {"status": "SUCCEEDED", "result": result}

    monkeypatch.setattr(lcm_mgmt, "_get_task", get_task)
    return monkeypatch


def test_the_apply_body_names_the_commit_and_the_eula(writes, ordered):
    result = lcm_mgmt.apply_upgrade(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
        confirm=True, accept_eula=True, hosts=["host-101"],
    )

    assert result["apply_task"] == "apply-1"
    assert result["commit"] == "c-1"
    assert writes.names() == ["scan_draft", "commit_draft", "apply_software"]
    kwargs = writes.calls[-1][2]
    assert kwargs == {"commit": "c-1", "hosts": ["host-101"], "accept_eula": True}


def test_a_failed_scan_stops_before_commit(writes, ordered):
    ordered.setattr(
        lcm_mgmt, "_get_task", lambda rest, task_id: {"status": "FAILED", "data": "bad"}
    )

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert "failed" in str(caught.value).lower() or "did not succeed" in str(caught.value)
    assert writes.names() == ["scan_draft"]


def test_a_failed_commit_is_reported_and_apply_is_not_called(writes, ordered):
    def fail_on_commit(rest, task_id):
        if task_id == "commit-task-1":
            return {"status": "FAILED", "result": "disk full"}
        return {"status": "SUCCEEDED", "result": {"issues": []}}

    ordered.setattr(lcm_mgmt, "_get_task", fail_on_commit)

    with pytest.raises(LcmError):
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert writes.names() == ["scan_draft", "commit_draft"]


def test_a_commit_without_a_readable_commit_id_stops_before_apply(writes, ordered):
    ordered.setattr(
        lcm_mgmt, "_get_task",
        lambda rest, task_id: {
            "status": "SUCCEEDED",
            "result": {"issues": []} if task_id == "scan-1" else {},
        },
    )

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert "DESIRED image" in str(caught.value)
    assert writes.names() == ["scan_draft", "commit_draft"]


def test_an_unrecognised_task_state_is_not_a_pass(writes, ordered):
    ordered.setattr(
        lcm_mgmt, "_get_task", lambda rest, task_id: {"status": "SOMETHING_NEW"}
    )

    with pytest.raises(LcmError):
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert writes.names() == ["scan_draft"]


def test_a_scan_without_a_task_id_stops_before_commit(writes, ordered):
    writes.returns["scan_draft"] = None

    with pytest.raises(LcmError):
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert writes.names() == ["scan_draft"]


# -- wait_task -------------------------------------------------------------


class _Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def test_wait_task_polls_until_success(monkeypatch):
    states = iter([{"status": "RUNNING"}, {"status": "RUNNING"}, {"status": "SUCCEEDED"}])
    monkeypatch.setattr(lcm_mgmt, "_get_task", lambda *a: next(states))
    clock = _Clock()

    task = lcm_mgmt.wait_task(
        object(), "t-1", what="scan", timeout=30, poll=2, clock=clock, sleep=clock.sleep
    )

    assert task["status"] == "SUCCEEDED"
    assert clock.t == 4.0


def test_wait_task_timeout_does_not_claim_failure(monkeypatch):
    monkeypatch.setattr(lcm_mgmt, "_get_task", lambda *a: {"status": "RUNNING"})
    clock = _Clock()

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.wait_task(
            object(), "t-1", what="scan", timeout=4, poll=2, clock=clock, sleep=clock.sleep
        )

    text = str(caught.value)
    assert "may still succeed" in text
    assert "FAILED" not in text


def test_wait_task_reports_a_vanished_task_as_unknown(monkeypatch):
    def missing(*_a):
        raise RestError("task not found")

    monkeypatch.setattr(lcm_mgmt, "_get_task", missing)

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.wait_task(object(), "t-1", what="commit")

    assert "outcome is unknown" in str(caught.value)


# -- apply: the scan report is read, not just awaited ----------------------


def _scan_report(monkeypatch, report):
    """Every task succeeds; the scan task carries ``report`` as its result."""

    def get_task(_rest, task_id):
        if task_id == "scan-1":
            return {"status": "SUCCEEDED", "result": report}
        return {"status": "SUCCEEDED", "result": {"commit": "c-1"}}

    monkeypatch.setattr(lcm_mgmt, "_get_task", get_task)


def test_a_scan_report_with_a_blocking_issue_stops_before_commit(writes, drafts, monkeypatch):
    _scan_report(monkeypatch, {"issues": [
        {"type": "ERROR", "message": "Add-on partner-a is incompatible with the target image"}
    ]})

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    text = str(caught.value)
    assert "incompatible" in text
    assert "nothing was committed" in text.lower()
    assert writes.names() == ["scan_draft"]


def test_a_scan_report_this_tool_cannot_read_stops_before_commit(writes, drafts, monkeypatch):
    """An empty or unexpected result is not "no issues" — it is unknown."""
    _scan_report(monkeypatch, {"status": "SUCCEEDED"})

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert "cannot interpret" in str(caught.value)
    assert writes.names() == ["scan_draft"]


def test_a_scan_issue_with_an_unknown_severity_is_not_ignored(writes, drafts, monkeypatch):
    _scan_report(monkeypatch, {"issues": [{"type": "SOMETHING_NEW", "message": "hmm"}]})

    with pytest.raises(LcmError) as caught:
        lcm_mgmt.apply_upgrade(
            object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
            confirm=True, accept_eula=True,
        )

    assert "cannot interpret" in str(caught.value)
    assert writes.names() == ["scan_draft"]


def test_scan_warnings_are_surfaced_and_do_not_block(writes, drafts, monkeypatch):
    _scan_report(monkeypatch, {"issues": [
        {"type": "WARNING", "message": "Deprecated driver will be removed in a later release"}
    ]})

    result = lcm_mgmt.apply_upgrade(
        object(), object(), cluster_name=CLUSTER, image_version=IMAGE,
        confirm=True, accept_eula=True,
    )

    assert result["scan_warnings"] == [
        {"severity": "WARNING", "message": "Deprecated driver will be removed in a later release"}
    ]
    assert writes.names() == ["scan_draft", "commit_draft", "apply_software"]


@pytest.mark.parametrize('hosts,rows',
    [(['host-other'], [{'host_id': 'host-101'}]), (['host-101'], [{'host_id': None}])])
def test_selected_hosts_refuse_before_any_write(writes, drafts, monkeypatch, hosts, rows):
    _patch_measure(monkeypatch, hosts=rows)
    with pytest.raises(GateRefusedError):
        lcm_mgmt.apply_upgrade(object(), object(), cluster_name=CLUSTER,
                              image_version=IMAGE, hosts=hosts, confirm=True, accept_eula=True)
    assert writes.names() == []


def test_selection_is_in_preview(writes, drafts):
    out = lcm_mgmt.apply_upgrade(object(), object(), cluster_name=CLUSTER,
                                image_version=IMAGE, hosts=['host-101'])
    assert out['blast_radius']['selected_host_ids'] == ['host-101']
    assert writes.names() == []


@pytest.mark.parametrize('error', [
    RestAuthError('denied (403)'), RestConflictError('conflict (409)'),
                                  RestNotReadyError('server (500)'),
                                  RestNotReadyError('transport timeout')])
def test_apply_error_after_commit_retains_partial_state(writes, ordered, error):
    writes.errors['apply_software'] = error
    with pytest.raises(LcmError) as caught:
        lcm_mgmt.apply_upgrade(object(), object(), cluster_name=CLUSTER,
                              image_version=IMAGE, confirm=True, accept_eula=True)
    text = str(caught.value)
    assert 'c-1' in text and 'desired image' in text
    assert 'unknown' in text and 'retry' in text
    assert writes.names() == ['scan_draft', 'commit_draft', 'apply_software']


def test_documented_draft_map_reaches_preview(writes, monkeypatch):
    from vmware_aiops.rest import lcm
    class Rest:
        def get_json(self, path):
            return {'d-1': {'owner': 'operator'}}
    monkeypatch.setattr(lcm_mgmt, '_list_drafts', lambda *a: lcm.list_drafts(Rest(), CLUSTER_ID))
    monkeypatch.setattr(lcm_mgmt, '_get_draft', lambda *a: {'base_image': {'version': IMAGE}})
    out = lcm_mgmt.apply_upgrade(object(), object(), cluster_name=CLUSTER, image_version=IMAGE)
    assert out['blast_radius']['draft'] == 'd-1'
    assert out['blast_radius']['unmeasured'] == []
