"""Image-mode conversion: preview by default, and an unreadable check is not a pass.

The conversion replaces how a cluster is updated, so the ordering matters: no
check task and no enable PUT may happen behind a refused call. The check report
is the platform's own answer, and this tool has not seen it on a live vCenter yet
— every unreadable shape therefore refuses rather than passing as clean.
"""

from __future__ import annotations

import copy
from types import SimpleNamespace

import pytest

from vmware_aiops.ops import lcm_common, lcm_convert
from vmware_aiops.ops.gate import GateRefusedError
from vmware_aiops.ops.lcm_common import LcmError
from vmware_aiops.rest.client import RestNotFoundError

CLUSTER = "cls01"
CLUSTER_ID = "domain-c49"


def _host(name="esx-01", version="8.0.3"):
    return SimpleNamespace(
        name=name,
        _moId=f"host-{name}",
        config=SimpleNamespace(product=SimpleNamespace(version=version, build="24022510")),
        runtime=SimpleNamespace(inMaintenanceMode=False),
        vm=[],
    )


def _cluster(hosts=()):
    return SimpleNamespace(name=CLUSTER, _moId=CLUSTER_ID, host=list(hosts))


class _Rest:
    def product_version(self):
        return "8.0.3.0"


@pytest.fixture
def wired(monkeypatch):
    """Wire the measure to a cluster and REST double; returns a setter."""

    def _wire(cluster, *, enabled=False, version="8.0.3.0"):
        monkeypatch.setattr(lcm_common, "find_cluster_by_name", lambda si, n: cluster)
        monkeypatch.setattr(
            lcm_convert, "_enablement", lambda rest, cid: {"enabled": enabled}
        )
        rest = _Rest()
        rest.product_version = lambda: version
        return lcm_convert.measure_conversion(object(), rest, cluster_name=cluster.name)

    return _wire


def _radius(**overrides):
    data = {
        "cluster": CLUSTER,
        "cluster_id": CLUSTER_ID,
        "vcenter_version": "8.0.3.0",
        "image_mode": False,
        "host_count": 1,
        "hosts": [{"name": "esx-01", "host_id": "host-101"}],
        "irreversible": "Image mode is not undone by this tool.",
        "blockers": [],
        "unmeasured": [],
    }
    data.update(overrides)
    return data


# -- measurement -----------------------------------------------------------


def test_an_already_image_managed_cluster_is_a_blocker_not_a_second_enable(wired):
    out = wired(_cluster(hosts=[_host()]), enabled=True)

    assert out["image_mode"] is True
    assert any("already managed by a single image" in b for b in out["blockers"])


def test_a_cluster_without_hosts_is_blocked(wired):
    out = wired(_cluster(), enabled=False)

    assert any("has no hosts" in b for b in out["blockers"])


def test_a_host_older_than_esxi_7_is_blocked(wired):
    out = wired(_cluster(hosts=[_host(version="6.7.0")]), enabled=False)

    assert any("older than ESXi 7.0" in b for b in out["blockers"])


def test_an_unreadable_enablement_field_is_unmeasured(wired):
    out = wired(_cluster(hosts=[_host()]), enabled=None)

    assert out["image_mode"] is None
    assert "image_mode" in out["unmeasured"]


# -- check report ----------------------------------------------------------


def _task(result):
    return {"status": "SUCCEEDED", "result": result}


def test_a_clean_entity_check_report_is_interpretable():
    report = lcm_convert.check_report(
        _task(
            [
                {
                    "type": "CLUSTER",
                    "cluster": CLUSTER_ID,
                    "status": "OK",
                    "check_statuses": [
                        {"status": "OK", "check": {"name": "software"}},
                    ],
                }
            ]
        )
    )

    assert report == {"interpretable": True, "blocking": [], "warnings": []}


def test_a_missing_check_list_is_uninterpretable_not_clean():
    report = lcm_convert.check_report(
        _task([{"type": "CLUSTER", "status": "OK"}])
    )

    assert report["interpretable"] is False


def test_an_unknown_status_is_uninterpretable():
    report = lcm_convert.check_report(
        _task([{"type": "CLUSTER", "status": "SOMETHING_NEW", "check_statuses": []}])
    )

    assert report["interpretable"] is False


def test_retry_is_blocking_not_advisory():
    report = lcm_convert.check_report(
        _task([{"type": "CLUSTER", "status": "RETRY", "check_statuses": []}])
    )

    assert report["interpretable"] is True
    assert [issue["severity"] for issue in report["blocking"]] == ["RETRY"]


def test_a_nested_error_names_the_check_and_its_message():
    report = lcm_convert.check_report(
        _task(
            [
                {
                    "type": "HOST",
                    "host": "host-101",
                    "status": "OK",
                    "check_statuses": [
                        {
                            "status": "ERROR",
                            "check": {"name": "hardware"},
                            "issues": [{"default_message": "unsupported CPU"}],
                        }
                    ],
                }
            ]
        )
    )

    assert report["interpretable"] is True
    assert "hardware" in report["blocking"][0]["message"]
    assert "unsupported CPU" in report["blocking"][0]["message"]


def test_a_warning_does_not_block():
    report = lcm_convert.check_report(
        _task(
            [
                {
                    "type": "CLUSTER",
                    "status": "WARNING",
                    "check_statuses": [
                        {
                            "status": "WARNING",
                            "check": {"name": "software"},
                            "issues": [{"default_message": "depot is stale"}],
                        }
                    ],
                }
            ]
        )
    )

    assert report["interpretable"] is True
    assert report["blocking"] == []
    assert "depot is stale" in report["warnings"][0]["message"]


def test_a_report_that_is_not_a_list_is_uninterpretable():
    report = lcm_convert.check_report(_task({"status": "OK"}))

    assert report["interpretable"] is False


def test_an_empty_check_list_is_not_a_clean_report():
    """Nothing was checked is not the same answer as nothing was wrong."""
    report = lcm_convert.check_report(_task([]))

    assert report["interpretable"] is False


def test_an_ok_entity_with_no_checks_is_not_clean():
    report = lcm_convert.check_report(
        _task([{"type": "CLUSTER", "status": "OK", "check_statuses": []}])
    )

    assert report["interpretable"] is False


def test_the_documented_entity_results_report_is_read():
    """`last-check-result` carries entity_results; it is a report, not a task body."""
    report = lcm_convert.check_report(
        {
            "entity_results": [
                {
                    "type": "CLUSTER",
                    "status": "OK",
                    "check_statuses": [{"status": "OK", "check": {"name": "software"}}],
                }
            ]
        }
    )

    assert report == {"interpretable": True, "blocking": [], "warnings": []}


def test_a_task_data_field_is_read_like_a_result():
    report = lcm_convert.check_report(
        {
            "status": "SUCCEEDED",
            "data": [
                {
                    "type": "CLUSTER",
                    "status": "OK",
                    "check_statuses": [{"status": "OK", "check": {"name": "software"}}],
                }
            ],
        }
    )

    assert report["interpretable"] is True


def test_a_localized_check_name_and_resolution_reach_the_agent():
    """Both name and issues are documented LocalizableMessage objects."""
    report = lcm_convert.check_report(
        _task(
            [
                {
                    "type": "HOST",
                    "host": "host-101",
                    "status": "OK",
                    "check_statuses": [
                        {
                            "status": "ERROR",
                            "check": {
                                "name": {"default_message": "Hardware compatibility"},
                                "description": {"default_message": "check the HCL"},
                            },
                            "check_issues": [
                                {
                                    "description": {"default_message": "CPU model unsupported"},
                                    "resolution": {"default_message": "replace the CPU"},
                                }
                            ],
                        }
                    ],
                }
            ]
        )
    )

    message = report["blocking"][0]["message"]
    assert "Hardware compatibility" in message
    assert "CPU model unsupported" in message
    assert "fix: replace the CPU" in message


# -- execution -------------------------------------------------------------


class _Writes:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.returns = {"check": "check-1", "enable": "enable-1"}
        self.errors: dict[str, Exception] = {}
        self.last_check_calls = 0
        # Default: vCenter has no report to hand back, which must refuse.
        self.last_check_returns: object = RestNotFoundError("no last-check-result report")

    def make(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, kwargs))
            failure = self.errors.get(name)
            if failure is not None:
                raise failure
            return self.returns.get(name)

        return call

    def names(self):
        return [name for name, _ in self.calls]

    def last_check(self, *_a, **_k):
        self.last_check_calls += 1
        if isinstance(self.last_check_returns, Exception):
            raise self.last_check_returns
        return self.last_check_returns


@pytest.fixture
def writes(monkeypatch):
    """Execution doubles: the default measurement plus recorded write calls."""
    monkeypatch.setattr(
        lcm_convert, "measure_conversion", lambda *a, **k: copy.deepcopy(_radius())
    )
    w = _Writes()
    monkeypatch.setattr(lcm_convert, "_check_enablement", w.make("check"))
    monkeypatch.setattr(lcm_convert, "_enable_software", w.make("enable"))
    monkeypatch.setattr(lcm_convert, "wait_task", lambda *a, **k: k.get("task", {}))
    monkeypatch.setattr(lcm_convert, "_last_check_result", w.last_check)
    return w


def _patch_measure(monkeypatch, **overrides):
    monkeypatch.setattr(
        lcm_convert, "measure_conversion", lambda *a, **k: copy.deepcopy(_radius(**overrides))
    )


def test_enable_lcm_image_mode_previews_blast_radius_without_a_check(writes):
    out = lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER)

    assert out["action"] == "preview"
    assert out["blast_radius"]["cluster_id"] == CLUSTER_ID
    assert "irreversible" in out["blast_radius"]
    assert writes.names() == []


def test_confirm_with_a_blocker_never_runs_the_check(writes, monkeypatch):
    _patch_measure(monkeypatch, blockers=["no hosts"])

    with pytest.raises(GateRefusedError):
        lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert writes.names() == []


def test_confirm_with_an_unmeasured_field_never_runs_the_check(writes, monkeypatch):
    _patch_measure(monkeypatch, unmeasured=["host_versions"])

    with pytest.raises(GateRefusedError):
        lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert writes.names() == []


def test_an_unreadable_check_task_and_no_last_report_refuses(writes, monkeypatch):
    """A task body with no readable result plus no last-check report is not a pass."""
    monkeypatch.setattr(
        lcm_convert, "wait_task", lambda *a, **k: {"status": "SUCCEEDED", "result": {"x": 1}}
    )

    with pytest.raises(LcmError) as caught:
        lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert "could not be read" in str(caught.value)
    assert writes.last_check_calls == 1
    assert writes.names() == ["check"]


def _clean_report():
    return {
        "entity_results": [
            {
                "type": "CLUSTER",
                "status": "OK",
                "check_statuses": [{"status": "OK", "check": {"name": "software"}}],
            }
        ]
    }


def test_a_check_task_without_a_result_reads_the_last_check_report(writes, monkeypatch):
    """The check operation returns only a task id; the verdict is the report."""
    monkeypatch.setattr(lcm_convert, "wait_task", lambda *a, **k: {"status": "SUCCEEDED"})
    monkeypatch.setattr(lcm_convert, "_enablement", lambda *a: {"enabled": True})
    writes.last_check_returns = _clean_report()

    out = lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert out["action"] == "image_mode_enabled"
    assert out["check_warnings"] == []
    assert writes.last_check_calls == 1
    assert writes.names() == ["check", "enable"]


def test_check_warnings_from_the_last_check_report_are_returned(writes, monkeypatch):
    monkeypatch.setattr(lcm_convert, "wait_task", lambda *a, **k: {"status": "SUCCEEDED"})
    monkeypatch.setattr(lcm_convert, "_enablement", lambda *a: {"enabled": True})
    writes.last_check_returns = {
        "entity_results": [
            {
                "type": "CLUSTER",
                "status": "WARNING",
                "check_statuses": [
                    {
                        "status": "WARNING",
                        "check": {"name": "depot"},
                        "issues": [{"default_message": "depot is stale"}],
                    }
                ],
            }
        ]
    }

    out = lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert "depot is stale" in out["check_warnings"][0]["message"]
    assert writes.names() == ["check", "enable"]


def test_a_blocking_last_check_report_stops_before_enable(writes, monkeypatch):
    monkeypatch.setattr(lcm_convert, "wait_task", lambda *a, **k: {"status": "SUCCEEDED"})
    writes.last_check_returns = {
        "entity_results": [
            {"type": "HOST", "host": "host-101", "status": "ERROR", "check_statuses": []}
        ]
    }

    with pytest.raises(LcmError) as caught:
        lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert "blocking" in str(caught.value)
    assert writes.names() == ["check"]


def test_a_blocking_check_stops_before_enable(writes, monkeypatch):
    monkeypatch.setattr(
        lcm_convert,
        "wait_task",
        lambda *a, **k: _task(
            [{"type": "HOST", "host": "host-101", "status": "ERROR", "check_statuses": []}]
        ),
    )

    with pytest.raises(LcmError) as caught:
        lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert "blocking" in str(caught.value)
    assert writes.names() == ["check"]


def test_a_clean_check_enables_and_reads_the_mode_back(writes, monkeypatch):
    monkeypatch.setattr(
        lcm_convert,
        "wait_task",
        lambda *a, **k: _task(
            [{"type": "CLUSTER", "status": "OK", "check_statuses": [{"status": "OK"}]}]
        ),
    )
    monkeypatch.setattr(lcm_convert, "_enablement", lambda *a: {"enabled": True})

    out = lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert out["action"] == "image_mode_enabled"
    assert out["enable_task"] == "enable-1"
    assert writes.names() == ["check", "enable"]


def test_a_check_without_a_task_id_changes_nothing(writes):
    writes.returns["check"] = None

    with pytest.raises(LcmError):
        lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert writes.names() == ["check"]


def test_an_enable_without_a_task_id_is_not_reported_as_enabled(writes, monkeypatch):
    monkeypatch.setattr(
        lcm_convert,
        "wait_task",
        lambda *a, **k: _task(
            [{"type": "CLUSTER", "status": "OK", "check_statuses": [{"status": "OK"}]}]
        ),
    )
    writes.returns["enable"] = None

    with pytest.raises(LcmError) as caught:
        lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert "may or may not have changed" in str(caught.value)


def test_a_successful_enable_task_that_does_not_read_back_as_enabled_fails(writes, monkeypatch):
    monkeypatch.setattr(
        lcm_convert,
        "wait_task",
        lambda *a, **k: _task(
            [{"type": "CLUSTER", "status": "OK", "check_statuses": [{"status": "OK"}]}]
        ),
    )
    monkeypatch.setattr(lcm_convert, "_enablement", lambda *a: {"enabled": False})

    with pytest.raises(LcmError) as caught:
        lcm_convert.enable_image_mode(object(), object(), cluster_name=CLUSTER, confirm=True)

    assert "does not report the cluster as image-managed" in str(caught.value)
