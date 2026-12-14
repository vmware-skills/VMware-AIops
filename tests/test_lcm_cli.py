"""The `vmware-aiops lcm` surface: one line per fact, and errors that teach."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from typer.testing import CliRunner

from vmware_aiops.cli import lcm as cli_lcm
from vmware_aiops.cli._root import app
from vmware_aiops.ops.lcm_common import LcmError


def _run(*argv: str, input: str | None = None):
    return CliRunner().invoke(app, ["lcm", *argv], input=input)


def _readiness_result(**overrides):
    result = {
        "cluster": "cls01",
        "cluster_id": "domain-c8",
        "vcenter_version": "8.0.3.0",
        "target_image": "9.0.2-24500000",
        "image_mode": True,
        "current_image": "8.0.3-24022510",
        "host_count": 1,
        "hosts": [
            {
                "name": "esx-01",
                "version": "8.0.3",
                "build": "24022510",
                "maintenance_mode": False,
                "powered_on_vm_count": 2,
            }
        ],
        "all_at_target": False,
        "drs": {"enabled": True, "behavior": "fullyAutomated"},
        "ha_enabled": True,
        "vsan": False,
        "depot": {"target_present": True, "available_versions": ["9.0.2-24500000"]},
        "note": "Readiness only; nothing was changed.",
        "blockers": [],
        "unmeasured": [],
    }
    result.update(overrides)
    return result


def test_lcm_is_a_top_level_command():
    result = CliRunner().invoke(app, ["--help"])

    assert result.exit_code == 0
    assert "lcm" in result.output


def test_lcm_help_names_every_write_command():
    result = CliRunner().invoke(app, ["lcm", "--help"])

    assert result.exit_code == 0, result.output
    for name in ("prepare", "push", "enable-image-mode", "apply"):
        assert name in result.output


def test_images_lists_versions(monkeypatch):
    rest = SimpleNamespace(product_version=lambda: "8.0.3.0")
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: rest)
    monkeypatch.setattr(
        "vmware_aiops.rest.lcm.list_base_images",
        lambda _rest: [{"version": "9.0.2-24500000", "display_name": "ESXi 9.0.2"}],
    )

    result = _run("images")

    assert result.exit_code == 0, result.output
    assert "9.0.2-24500000" in result.output
    assert "8.0.3.0" in result.output


def test_an_empty_depot_names_the_remedy(monkeypatch):
    rest = SimpleNamespace(product_version=lambda: "8.0.3.0")
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: rest)
    monkeypatch.setattr("vmware_aiops.rest.lcm.list_base_images", lambda _rest: [])

    result = _run("images")

    assert result.exit_code == 0
    assert "offline bundle" in result.output


def test_readiness_shows_blockers_and_unmeasured(monkeypatch):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_readiness.measure_upgrade_readiness",
        lambda **_kw: _readiness_result(
            blockers=["Cluster 'cls01' is not managed by a single image."],
            unmeasured=["depot"],
        ),
    )

    result = _run("readiness", "cls01", "--image", "9.0.2-24500000")

    assert result.exit_code == 0, result.output
    assert "is not managed by a single image" in result.output
    assert "depot could not be read" in result.output
    assert "esx-01" in result.output


def test_readiness_with_no_blockers_says_so(monkeypatch):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_readiness.measure_upgrade_readiness",
        lambda **_kw: _readiness_result(),
    )

    result = _run("readiness", "cls01")

    assert result.exit_code == 0
    assert "No blockers reported." in result.output


def test_a_missing_cluster_prints_one_teaching_line(monkeypatch):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())

    def boom(**_kw):
        raise LcmError("Cluster 'nope' not found. Run 'vmware-aiops summary' to list clusters.")

    monkeypatch.setattr("vmware_aiops.ops.lcm_readiness.measure_upgrade_readiness", boom)

    result = _run("readiness", "nope")

    assert result.exit_code == 1
    assert "Cluster 'nope' not found." in result.output
    assert "vmware-aiops summary" in result.output
    assert "Traceback" not in result.output


def test_status_prints_the_stage_and_compliance(monkeypatch):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_status.measure_upgrade_status",
        lambda **_kw: {
            "cluster": "cls01",
            "cluster_id": "domain-c8",
            "vcenter_version": "9.0.3.0",
            "image_mode": True,
            "desired_image": "9.0.2-24500000",
            "host_count": 2,
            "hosts": [],
            "hosts_at_desired_image": True,
            "compliance": {
                "status": "COMPLIANT",
                "scan_time": "2026-12-13T10:00:00Z",
                "compliant": 2,
                "non_compliant": 0,
                "unavailable": 0,
                "incompatible": 0,
                "unknown": 0,
            },
            "drafts": {"count": 0, "ids": []},
            "last_apply": {"available": True, "status": "SUCCESS", "end_time": None},
            "stage": "compliant",
            "stage_note": "Every host matches the desired software specification.",
            "unmeasured": [],
            "note": "Status only; nothing was changed.",
        },
    )

    result = _run("status", "cls01")

    assert result.exit_code == 0, result.output
    assert "compliant" in result.output
    assert "non_compliant=0" in result.output
    assert "SUCCESS" in result.output


# -- prepare / apply -------------------------------------------------------


def test_prepare_prints_the_draft_and_its_tasks(monkeypatch):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_mgmt.prepare_upgrade",
        lambda *_a, **_kw: {
            "action": "prepared",
            "draft": "d-1",
            "target_image": "8.0.3-0.35.24280767",
            "validate_task": "v-1",
            "scan_task": "s-1",
            "note": "No desired state changed.",
        },
    )

    result = _run("prepare", "cls01", "--image", "8.0.3-0.35.24280767")

    assert result.exit_code == 0, result.output
    assert "d-1" in result.output
    assert "s-1" in result.output


def test_prepare_noop_says_nothing_was_created(monkeypatch):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_mgmt.prepare_upgrade",
        lambda *_a, **_kw: {"action": "noop", "hint": "Every host already runs this image."},
    )

    result = _run("prepare", "cls01", "--image", "8.0.3-0.35.24280767")

    assert result.exit_code == 0
    assert "already runs this image" in result.output


def _radius(**overrides):
    data = _readiness_result(
        draft="d-1",
        irreversible="A failed remediation does not roll back.",
    )
    data.update(overrides)
    return data


@pytest.fixture
def no_writes(monkeypatch):
    """Fail the test if the CLI reaches the executor on a preview/refusal path."""
    calls: list[dict] = []

    def apply(*_a, **kwargs):
        calls.append(kwargs)
        return {
            "action": "apply_started", "commit": "c-1", "apply_task": "a-1",
            "note": "Remediation is asynchronous.",
        }

    monkeypatch.setattr("vmware_aiops.ops.lcm_mgmt.apply_upgrade", apply)
    return calls


def test_apply_dry_run_never_asks_and_never_executes(monkeypatch, no_writes):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_mgmt.measure_apply_blast_radius",
        lambda *_a, **_kw: _radius(),
    )

    result = _run(
        "apply", "cls01", "--image", "8.0.3-0.35.24280767", "--dry-run"
    )

    assert result.exit_code == 0, result.output
    assert "Dry run" in result.output
    assert no_writes == []


def test_apply_without_the_eula_flag_refuses_before_prompting(monkeypatch, no_writes):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_mgmt.measure_apply_blast_radius",
        lambda *_a, **_kw: _radius(),
    )

    result = _run("apply", "cls01", "--image", "8.0.3-0.35.24280767")

    assert result.exit_code != 0
    assert "accept-eula" in result.output
    assert no_writes == []


def test_apply_with_a_blocker_stops_before_prompting(monkeypatch, no_writes):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_mgmt.measure_apply_blast_radius",
        lambda *_a, **_kw: _radius(blockers=["DRS is disabled and 2 VM(s) are powered on."]),
    )

    result = _run(
        "apply", "cls01", "--image", "8.0.3-0.35.24280767", "--accept-eula"
    )

    assert result.exit_code == 1
    assert "DRS is disabled" in result.output
    assert no_writes == []


def test_apply_declining_the_second_prompt_does_not_execute(monkeypatch, no_writes):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_mgmt.measure_apply_blast_radius",
        lambda *_a, **_kw: _radius(),
    )

    result = _run(
        "apply", "cls01", "--image", "8.0.3-0.35.24280767", "--accept-eula",
        input="y\nn\n",
    )

    assert result.exit_code != 0
    assert no_writes == []


def test_apply_after_both_confirmations_executes_with_the_gate_open(monkeypatch, no_writes):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_mgmt.measure_apply_blast_radius",
        lambda *_a, **_kw: _radius(),
    )

    result = _run(
        "apply", "cls01", "--image", "8.0.3-0.35.24280767", "--accept-eula",
        input="y\ny\n",
    )

    assert result.exit_code == 0, result.output
    assert no_writes == [
        {
            "cluster_name": "cls01",
            "image_version": "8.0.3-0.35.24280767",
            "confirm": True,
            "accept_eula": True,
            "draft_id": None,
            "hosts": None,
        }
    ]


def test_status_escapes_what_vcenter_says(monkeypatch):
    """vCenter text reaches Rich; a stray '[' must print, not become markup."""
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_status.measure_upgrade_status",
        lambda **_kw: {
            "cluster": "cls01",
            "cluster_id": "domain-c8",
            "vcenter_version": "9.0.3.0",
            "image_mode": True,
            "desired_image": "9.0.2-24500000",
            "host_count": 0,
            "hosts": [],
            "hosts_at_desired_image": None,
            "compliance": {
                "status": "[bold]COMPLIANT", "scan_time": "[t]",
                "compliant": 0, "non_compliant": 0, "unavailable": 0,
                "incompatible": 0, "unknown": 0,
            },
            "drafts": {"count": 1, "ids": ["d[1]"]},
            "last_apply": {"available": False, "status": "no_report"},
            "stage": "no_hosts",
            "stage_note": "[note]",
            "unmeasured": [],
            "note": "Status only; nothing was changed.",
        },
    )

    result = _run("status", "cls01")

    assert result.exit_code == 0, result.output
    assert "[bold]COMPLIANT" in result.output
    assert "[t]" in result.output
    assert "d[1]" in result.output


def test_status_with_no_drafts_says_none_not_an_empty_pair(monkeypatch):
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_status.measure_upgrade_status",
        lambda **_kw: {
            "cluster": "cls01", "cluster_id": "domain-c8", "vcenter_version": "9.0.3.0",
            "image_mode": True, "desired_image": "9.0.2-24500000", "host_count": 0,
            "hosts": [], "hosts_at_desired_image": None, "compliance": None,
            "drafts": {"count": 0, "ids": []},
            "last_apply": {"available": False, "status": "no_report"},
            "stage": "no_hosts", "stage_note": "no hosts", "unmeasured": [],
            "note": "Status only; nothing was changed.",
        },
    )

    result = _run("status", "cls01")

    assert result.exit_code == 0, result.output
    assert "(none)" in result.output
    assert "()" not in result.output


# -- image-mode conversion / staging ---------------------------------------


def _conversion(**overrides):
    data = {
        "cluster": "cls01",
        "cluster_id": "domain-c49",
        "vcenter_version": "8.0.3.0",
        "image_mode": False,
        "host_count": 1,
        "hosts": [{"name": "esx-01", "host_id": "host-101", "version": "8.0.3"}],
        "irreversible": "Image mode is not undone by this tool.",
        "blockers": [],
        "unmeasured": [],
    }
    data.update(overrides)
    return data


def test_enable_image_mode_dry_run_never_asks_and_never_converts(monkeypatch):
    executed: list[dict] = []
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_convert.measure_conversion", lambda *_a, **_k: _conversion()
    )
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_convert.enable_image_mode",
        lambda *_a, **kwargs: executed.append(kwargs),
    )

    result = _run("enable-image-mode", "cls01", "--dry-run")

    assert result.exit_code == 0, result.output
    assert "not undone" in result.output
    assert executed == []


def test_enable_image_mode_refuses_a_blocker_before_prompting(monkeypatch):
    executed: list[dict] = []
    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_convert.measure_conversion",
        lambda *_a, **_k: _conversion(blockers=["already image-managed"]),
    )
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_convert.enable_image_mode",
        lambda *_a, **kwargs: executed.append(kwargs),
    )

    result = _run("enable-image-mode", "cls01")

    assert result.exit_code == 1
    assert "already image-managed" in result.output
    assert executed == []


def test_enable_image_mode_after_both_confirmations_converts(monkeypatch):
    executed: list[dict] = []

    def convert(*_a, **kwargs):
        executed.append(kwargs)
        return {
            "action": "image_mode_enabled",
            "cluster": "cls01",
            "check_task": "c-1",
            "enable_task": "e-1",
            "check_warnings": [{"severity": "WARNING", "message": "the depot is stale"}],
            "note": "Image mode is enabled.",
        }

    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_convert.measure_conversion", lambda *_a, **_k: _conversion()
    )
    monkeypatch.setattr("vmware_aiops.ops.lcm_convert.enable_image_mode", convert)

    result = _run("enable-image-mode", "cls01", input="y\ny\n")

    assert result.exit_code == 0, result.output
    assert executed == [{"cluster_name": "cls01", "confirm": True}]
    assert "the depot is stale" in result.output


def test_push_after_confirmation_stages_with_the_gate_open(monkeypatch):
    calls: list[dict] = []

    def push(*_a, **kwargs):
        calls.append(kwargs)
        if kwargs.get("confirm"):
            return {"action": "stage_started", "stage_task": "s-1", "note": "not waited on"}
        return {"action": "preview", "blast_radius": _radius()}

    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_stage.push_upgrade_image", push)

    result = _run("push", "cls01", "--image", "8.0.3-0.35.24280767", input="y\n")

    assert result.exit_code == 0, result.output
    assert calls[-1] == {
        "cluster_name": "cls01",
        "image_version": "8.0.3-0.35.24280767",
        "confirm": True,
        "hosts": None,
    }


def test_push_preview_shows_the_desired_image_and_no_invented_draft(monkeypatch):
    radius = {key: value for key, value in _radius().items() if key != "draft"}
    radius["desired_image"] = "8.0.3-0.35.24280767"

    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_stage.push_upgrade_image",
        lambda *_a, **_k: {"action": "preview", "blast_radius": radius},
    )

    result = _run("push", "cls01", "--image", "8.0.3-0.35.24280767", "--dry-run")

    assert result.exit_code == 0, result.output
    assert "desired image: 8.0.3-0.35.24280767" in result.output
    assert "draft:" not in result.output, "push has no draft; the line must not invent one"


def test_push_dry_run_prints_the_blast_radius_and_starts_nothing(monkeypatch):
    executed: list[dict] = []

    def push(*_a, **kwargs):
        if kwargs.get("confirm"):
            executed.append(kwargs)
            return {"action": "stage_started", "stage_task": "s-1", "note": "not waited on"}
        return {"action": "preview", "blast_radius": _radius()}

    monkeypatch.setattr(cli_lcm, "_get_connection", lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, "_rest", lambda target, config: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_stage.push_upgrade_image", push)

    result = _run("push", "cls01", "--image", "8.0.3-0.35.24280767", "--dry-run")

    assert result.exit_code == 0, result.output
    assert "Dry run" in result.output
    assert "None" not in result.output, "a missing irreversible line must not print None"
    assert executed == []


def test_apply_dry_run_passes_and_displays_selected_hosts(monkeypatch, no_writes):
    monkeypatch.setattr(cli_lcm, '_get_connection', lambda *_a: (object(), None))
    monkeypatch.setattr(cli_lcm, '_rest', lambda *_a: object())
    seen = []
    def measure(*args, **kwargs):
        seen.append(kwargs['hosts'])
        out = _radius()
        out['selected_host_ids'] = kwargs['hosts']
        return out
    monkeypatch.setattr('vmware_aiops.ops.lcm_mgmt.measure_apply_blast_radius', measure)
    out = _run('apply', 'cls01', '--image', '8.0.3-0.35.24280767',
               '--host', 'host-101', '--dry-run')
    assert out.exit_code == 0, out.output
    assert seen == [['host-101']]
    assert 'selected host IDs: host-101' in out.output
