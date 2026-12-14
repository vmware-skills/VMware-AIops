"""Status: what vCenter says about the cluster now, and a stage that never overclaims.

The cases that matter are the quiet ones — a host that could not be scanned, a
compliance payload whose buckets disagree with the host count, an endpoint this
vCenter version does not implement. Each has to come back ``unknown`` or
*unmeasured*, never ``compliant``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from vmware_aiops.ops import lcm_common, lcm_status
from vmware_aiops.rest.client import RestAuthError, RestNotFoundError, RestNotReadyError


def _host(name="esx-01", version="9.0.2", build="24500000"):
    return SimpleNamespace(
        name=name,
        _moId=f"host-{name}",
        config=SimpleNamespace(product=SimpleNamespace(version=version, build=build)),
        runtime=SimpleNamespace(inMaintenanceMode=False),
        vm=[],
    )


def _cluster(hosts=(), name="cls01"):
    return SimpleNamespace(name=name, _moId="domain-c8", host=list(hosts))


class _Rest:
    def __init__(
        self,
        *,
        enabled=True,
        software=None,
        drafts=None,
        compliance=None,
        last_apply=None,
        last_apply_error=None,
        enablement_error=None,
        drafts_error=None,
        version="9.0.3.0",
    ):
        self._enabled = enabled
        self._enablement_error = enablement_error
        self._software = software if software is not None else {"base_image": {"version": "9.0.2-24500000"}}
        self._drafts = drafts if drafts is not None else []
        self._compliance = compliance if compliance is not None else {}
        self._last_apply = last_apply if last_apply is not None else {"status": "SUCCESS", "end_time": "2026-12-01T00:00:00Z"}
        self._last_apply_error = last_apply_error
        self._drafts_error = drafts_error
        self._version = version

    def product_version(self):
        return self._version


@pytest.fixture(autouse=True)
def wired(monkeypatch):
    """Route the status reads through a REST double; the target is a fake here."""

    def _wire(cluster, rest):
        monkeypatch.setattr(lcm_common, "find_cluster_by_name", lambda si, n: cluster)

        def enablement(r, _c):
            if r._enablement_error is not None:
                raise r._enablement_error
            return {"enabled": r._enabled}

        monkeypatch.setattr(lcm_status, "rest_enablement", enablement)
        monkeypatch.setattr(lcm_status, "rest_software", lambda r, c: r._software)
        def list_drafts(r, c):
            if r._drafts_error is not None:
                raise r._drafts_error
            return r._drafts

        monkeypatch.setattr(lcm_status.lcm, "list_drafts", list_drafts)
        monkeypatch.setattr(lcm_status.lcm, "get_compliance", lambda r, c: r._compliance)

        def last_apply(r, c):
            if r._last_apply_error is not None:
                raise r._last_apply_error
            return r._last_apply

        monkeypatch.setattr(lcm_status.lcm, "get_last_apply_result", last_apply)
        return lcm_status.measure_upgrade_status(
            cluster_name=cluster.name, si=object(), rest=rest
        )

    return _wire


def _compliance(compliant=0, non_compliant=0, unavailable=0, incompatible=0, status="COMPLIANT"):
    return {
        "status": status,
        "scan_time": "2026-12-13T10:00:00Z",
        "compliant_hosts": [{"host": f"h{i}"} for i in range(compliant)],
        "non_compliant_hosts": [{"host": f"n{i}"} for i in range(non_compliant)],
        "unavailable_hosts": [{"host": f"u{i}"} for i in range(unavailable)],
        "incompatible_hosts": [{"host": f"i{i}"} for i in range(incompatible)],
    }


def test_compliant_cluster_reads_as_compliant(wired):
    out = wired(
        _cluster(hosts=[_host(), _host("esx-02")]),
        _Rest(compliance=_compliance(compliant=2)),
    )

    assert out["stage"] == "compliant"
    assert out["unmeasured"] == []
    assert out["compliance"]["compliant"] == 2
    assert out["hosts_at_desired_image"] is True
    assert out["last_apply"]["status"] == "SUCCESS"
    assert out["drafts"] == {"count": 0, "ids": []}


def test_a_non_compliant_host_is_reported_as_such(wired):
    out = wired(
        _cluster(hosts=[_host(), _host("esx-02")]),
        _Rest(compliance=_compliance(compliant=1, non_compliant=1, status="NON_COMPLIANT")),
    )

    assert out["stage"] == "not_compliant"
    assert out["compliance"]["non_compliant"] == 1


def test_an_unscannable_host_never_reads_as_compliant(wired):
    """The mirror of a false all-clear: one host was unreachable, not fine."""
    out = wired(
        _cluster(hosts=[_host(), _host("esx-02")]),
        _Rest(compliance=_compliance(compliant=1, unavailable=1, status="COMPLIANT")),
    )

    assert out["stage"] == "unknown"
    assert out["compliance"]["unavailable"] == 1


def test_bucket_total_that_disagrees_with_hosts_is_not_a_pass(wired):
    out = wired(
        _cluster(hosts=[_host(), _host("esx-02")]),
        _Rest(compliance=_compliance(compliant=1)),
    )

    assert out["stage"] == "unknown"


def test_a_draft_is_the_answer_even_when_hosts_also_differ(wired):
    out = wired(
        _cluster(hosts=[_host()]),
        _Rest(
            drafts=[{"draft": "d-1"}],
            compliance=_compliance(non_compliant=1, status="NON_COMPLIANT"),
        ),
    )

    assert out["stage"] == "draft_pending"
    assert out["drafts"] == {"count": 1, "ids": ["d-1"]}


def test_baseline_mode_is_named_not_guessed(wired):
    out = wired(_cluster(hosts=[_host()]), _Rest(enabled=False))

    assert out["stage"] == "baseline_mode"


def test_unreadable_enablement_is_unknown_and_unmeasured(wired):
    out = wired(
        _cluster(hosts=[_host()]),
        _Rest(enablement_error=RestNotReadyError("vCenter is busy")),
    )

    assert out["image_mode"] is None
    assert "image_mode" in out["unmeasured"]
    assert out["stage"] == "unknown"


def test_no_last_apply_report_is_an_answer_not_an_unreadable_field(wired):
    out = wired(
        _cluster(hosts=[_host()]),
        _Rest(last_apply_error=RestNotFoundError("no report")),
    )

    assert out["last_apply"] == {"available": False, "status": "no_report"}
    assert "last_apply" not in out["unmeasured"]


def test_a_busy_vcenter_marks_last_apply_unmeasured(wired):
    out = wired(
        _cluster(hosts=[_host()]),
        _Rest(last_apply_error=RestNotReadyError("busy")),
    )

    assert out["last_apply"]["status"] == "unmeasured"
    assert "last_apply" in out["unmeasured"]


def test_compliance_falling_back_to_a_host_map_keeps_buckets_apart():
    buckets = lcm_status.compliance_buckets(
        {
            "hosts": {
                "h1": {"status": "COMPLIANT"},
                "h2": {"status": "UNAVAILABLE"},
                "h3": {"status": "SOMETHING_NEW"},
            }
        }
    )

    assert buckets == {
        "compliant": 1,
        "non_compliant": 0,
        "unavailable": 1,
        "incompatible": 0,
        "unknown": 1,
    }


def test_stage_is_unknown_without_any_vcenter_answer():
    assert lcm_status.derive_stage(
        image_mode=True, drafts=None, buckets=None, host_total=None
    ) == "unknown"


def test_a_cluster_with_no_hosts_is_not_compliant(wired):
    """Live 8.0.3 vCenter answers COMPLIANT for a cluster with zero hosts."""
    out = wired(_cluster(hosts=[]), _Rest(compliance=_compliance()))

    assert out["stage"] == "no_hosts"
    assert out["host_count"] == 0


def test_unreadable_drafts_never_read_as_compliant():
    """drafts=None is "could not read", not "there are none" (形态 #1)."""
    buckets = {"compliant": 2, "non_compliant": 0, "unavailable": 0,
               "incompatible": 0, "unknown": 0}

    assert lcm_status.derive_stage(
        image_mode=True, drafts=None, buckets=buckets, host_total=2
    ) == "unknown"


def test_an_unreadable_draft_list_does_not_fall_through_to_compliant(wired):
    out = wired(
        _cluster(hosts=[_host(), _host("esx-02")]),
        _Rest(
            compliance=_compliance(compliant=2),
            drafts_error=RestNotReadyError("vCenter is busy"),
        ),
    )

    assert out["drafts"] is None
    assert "drafts" in out["unmeasured"]
    assert out["stage"] == "unknown"


def test_hosts_at_desired_image_requires_the_build_to_match(wired):
    """Same release, different build is not the target image."""
    out = wired(
        _cluster(hosts=[_host(version="9.0.2", build="24022510")]),
        _Rest(compliance=_compliance(compliant=1)),
    )

    assert out["desired_image"] == "9.0.2-24500000"
    assert out["hosts_at_desired_image"] is False


def test_hosts_at_desired_image_is_unknown_when_a_build_is_unreadable(wired):
    host = _host()
    del host.config.product.build
    out = wired(_cluster(hosts=[host]), _Rest(compliance=_compliance(compliant=1)))

    assert out["hosts_at_desired_image"] is None
    assert "host_builds" in out["unmeasured"]


def test_a_refused_read_is_an_authored_error_not_an_unmeasured_field(wired):
    """A 403 will not heal on a retry; the operator needs access-info, not 'unknown'."""
    with pytest.raises(lcm_status.LcmError) as caught:
        wired(
            _cluster(hosts=[_host()]),
            _Rest(enablement_error=RestAuthError("vCenter refused the REST request (HTTP 403).")),
        )

    assert "access-info" in str(caught.value)
