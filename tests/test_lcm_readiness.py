"""Read-only readiness: the truth the upgrade preview is built on.

Each case is a combination the estate really presents: baseline-mode clusters,
vCenter older than the target ESXi, a depot that has not synced the image, and
hosts whose version cannot be read. The last one must surface as *unknown*, not
as "fine" — that distinction is the whole point of the gate.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from pyVmomi import vim

from vmware_aiops.ops import lcm_common, lcm_readiness
from vmware_aiops.rest.client import RestNotReadyError

ON = vim.VirtualMachine.PowerState.poweredOn


class _Rest:
    def __init__(self, version="9.0.3.0", enabled=True, images=None, software=None):
        self._version = version
        self._enabled = enabled
        self._images = images if images is not None else ["9.0.2-24500000"]
        self._software = software if software is not None else {"base_image": {"version": "8.0.3-24022510"}}

    def product_version(self):
        return self._version

    def get_json(self, path, **_kw):
        raise AssertionError(f"unexpected direct REST read: {path}")


def _vm(power=ON):
    return SimpleNamespace(runtime=SimpleNamespace(powerState=power))


def _host(name="esx-01", version="8.0.3", build="24022510", vms=(), maintenance=False):
    return SimpleNamespace(
        name=name,
        _moId=f"host-{name}",
        config=SimpleNamespace(product=SimpleNamespace(version=version, build=build)),
        runtime=SimpleNamespace(inMaintenanceMode=maintenance),
        vm=list(vms),
    )


def _cluster(name="cls01", hosts=(), drs=False, ha=True, vsan=False):
    drs_cfg = SimpleNamespace(enabled=drs, defaultVmBehavior="fullyAutomated")
    return SimpleNamespace(
        name=name,
        _moId="domain-c8",
        host=list(hosts),
        configuration=SimpleNamespace(
            drsConfig=drs_cfg,
            dasConfig=SimpleNamespace(enabled=ha),
        ),
        configurationEx=SimpleNamespace(vsanConfigInfo=SimpleNamespace(enabled=vsan)),
    )


@pytest.fixture
def wired(monkeypatch):
    """Wire the measure to a cluster and a REST double; returns a setter."""

    def _wire(cluster, rest, target="9.0.2-24500000"):
        monkeypatch.setattr(lcm_common, "find_cluster_by_name", lambda si, n: cluster)
        monkeypatch.setattr(lcm_readiness, "_base_images", lambda r: [
            {"version": v, "display_name": f"ESXi {v}"} for v in rest._images
        ])
        monkeypatch.setattr(lcm_readiness, "_enablement", lambda r, c: {"enabled": rest._enabled})
        monkeypatch.setattr(lcm_readiness, "_software", lambda r, c: rest._software)
        return lcm_readiness.measure_upgrade_readiness(
            cluster_name=cluster.name, image_version=target, si=object(), rest=rest
        )

    return _wire


def test_ready_cluster_lists_hosts_and_the_target(wired):
    out = wired(_cluster(hosts=[_host(), _host("esx-02", vms=[_vm()])], drs=True), _Rest())

    assert out["blockers"] == []
    assert out["unmeasured"] == []
    assert out["image_mode"] is True
    assert out["target_image"] == "9.0.2-24500000"
    assert out["depot"]["target_present"] is True
    assert [h["name"] for h in out["hosts"]] == ["esx-01", "esx-02"]
    assert out["hosts"][1]["powered_on_vm_count"] == 1
    assert out["all_at_target"] is False
    assert out["cluster_id"] == "domain-c8"


def test_baseline_mode_is_a_blocker_not_a_silent_no_op(wired):
    out = wired(_cluster(hosts=[_host()]), _Rest(enabled=False))

    assert out["image_mode"] is False
    assert any("image" in b.lower() and "baseline" in b.lower() for b in out["blockers"])


def test_older_vcenter_cannot_be_asked_for_a_newer_esxi(wired):
    out = wired(_cluster(hosts=[_host(version="8.0.3")]), _Rest(version="8.0.3.0"))

    assert any("9.0.2" in b and "8.0.3" in b for b in out["blockers"])


def test_target_must_exist_in_the_depot(wired):
    out = wired(_cluster(hosts=[_host()]), _Rest(images=["8.0.3-24022510"]))

    assert out["depot"]["target_present"] is False
    assert any("depot" in b.lower() for b in out["blockers"])


def test_all_hosts_at_target_is_a_no_op(wired):
    out = wired(
        _cluster(hosts=[_host(version="9.0.2", build="24500000")]),
        _Rest(version="9.0.3.0", software={"base_image": {"version": "9.0.2-24500000"}}),
    )

    assert out["all_at_target"] is True
    assert out["blockers"] == []
    assert "already" in out["note"].lower()


def test_no_drs_plus_running_vms_blocks_a_cluster_wide_remediation(wired):
    out = wired(_cluster(hosts=[_host(vms=[_vm()])], drs=False), _Rest())

    assert any("DRS" in b for b in out["blockers"])


def test_unreadable_host_version_is_unmeasured_and_never_a_pass(wired):
    host = _host()
    del host.config.product.version
    out = wired(_cluster(hosts=[host]), _Rest())

    assert "host_versions" in out["unmeasured"]
    assert out["hosts"][0]["version"] is None
    assert out["all_at_target"] is None


def test_unreadable_enablement_degrades_to_unknown(wired, monkeypatch):
    def boom(_rest, _cluster):
        raise RestNotReadyError("vCenter is busy")

    monkeypatch.setattr(lcm_common, "find_cluster_by_name", lambda si, n: _cluster(hosts=[_host()], drs=True))
    monkeypatch.setattr(lcm_readiness, "_enablement", boom)
    monkeypatch.setattr(lcm_readiness, "_software", lambda r, c: {})
    monkeypatch.setattr(lcm_readiness, "_base_images", lambda r: [])
    out = lcm_readiness.measure_upgrade_readiness(
        cluster_name="cls01", image_version=None, si=object(), rest=_Rest()
    )

    assert out["image_mode"] is None
    assert "image_mode" in out["unmeasured"]
    assert out["blockers"] == []


def test_empty_cluster_is_a_blocker(wired):
    out = wired(_cluster(hosts=[]), _Rest())

    assert any("no host" in b.lower() for b in out["blockers"])


def test_without_a_target_image_readiness_lists_versions_but_blocks_nothing(wired, monkeypatch):
    monkeypatch.setattr(lcm_common, "find_cluster_by_name", lambda si, n: _cluster(hosts=[_host()]))
    monkeypatch.setattr(lcm_readiness, "_base_images", lambda r: [
        {"version": "9.0.2-24500000", "display_name": "ESXi 9.0.2"}
    ])
    monkeypatch.setattr(lcm_readiness, "_enablement", lambda r, c: {"enabled": True})
    monkeypatch.setattr(lcm_readiness, "_software", lambda r, c: {})

    out = lcm_readiness.measure_upgrade_readiness(
        cluster_name="cls01", image_version=None, si=object(), rest=_Rest()
    )

    assert out["target_image"] is None
    assert out["depot"]["available_versions"] == ["9.0.2-24500000"]
    assert out["blockers"] == []
    assert out["all_at_target"] is None


@pytest.mark.parametrize(
    ("image", "release", "build"),
    [
        ("8.0.3-0.35.24280767", "8.0.3", "24280767"),  # live 8.0.3 depot format
        ("9.0.2-24500000", "9.0.2", "24500000"),      # ISO-style version-build
        ("9.0.2", "9.0.2", None),
    ],
)
def test_image_version_splits_into_the_fields_a_host_reports(image, release, build):
    """A host reports version ``8.0.3`` + build ``24280767``, never the depot string."""
    assert lcm_common.split_image(image) == (release, build)


def test_all_at_target_is_unknown_when_a_host_build_is_unreadable(wired):
    host = _host(version="9.0.2")
    del host.config.product.build
    out = wired(
        _cluster(hosts=[host]),
        _Rest(version="9.0.3.0", software={"base_image": {"version": "9.0.2-24500000"}}),
    )

    assert out["all_at_target"] is None
    assert "host_builds" in out["unmeasured"]


def test_the_target_is_found_in_the_depot_beyond_the_listed_page(wired):
    """MAX_LISTED truncates what is shown, never what is claimed to exist."""
    versions = [f"9.0.{n}-24500{n:03d}" for n in range(1, 21)]

    out = wired(
        _cluster(hosts=[_host()], drs=True),
        _Rest(images=versions),
        target="9.0.19-24500019",
    )

    assert out["depot"]["target_present"] is True
    assert out["depot"]["available_total"] == 20
    assert out["depot"]["truncated"] is True
    assert len(out["depot"]["available_versions"]) == lcm_readiness.MAX_LISTED
    assert "9.0.19-24500019" not in out["depot"]["available_versions"]


def test_an_unreadable_drs_field_is_unmeasured_not_off(wired):
    """A DRS value nobody read must not silently disable the evacuation blocker."""
    cluster = _cluster(hosts=[_host(vms=[_vm()])])
    del cluster.configuration.drsConfig.enabled
    out = wired(cluster, _Rest())

    assert out["drs"]["enabled"] is None
    assert "drs" in out["unmeasured"]
