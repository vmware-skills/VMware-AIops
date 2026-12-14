"""Read-only status of a cluster's software state (where the upgrade stands now).

Everything here is derived from vCenter on the call, never from a file this
skill wrote: a draft created by another operator, a commit someone else made and
a remediation vCenter ran on its own all show up, and nothing goes stale.

The reported ``stage`` is deliberately narrow. It only claims a stage the reads
support: a stage nobody can read is ``unknown``, never "compliant", because an
upgrade tool that reports success for an unreadable cluster is the failure mode
this skill exists to avoid (empty result read as no problem — 形态 #1).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from vmware_policy import sanitize

from vmware_aiops.ops.lcm_common import (
    UNREAD,
    LcmError,
    cluster_id_of,
    host_row,
    hosts_at_image,
    read,
    resolve_cluster,
    rest_enablement,
    rest_software,
    try_read,
)
from vmware_aiops.rest import lcm
from vmware_aiops.rest.client import RestError, RestNotFoundError

if TYPE_CHECKING:
    from pyVmomi.vim import ServiceInstance

    from vmware_aiops.rest.client import VsphereRest

#: vLCM reports host compliance as four sibling arrays; names verified against a
#: live VCF 9.1 vCenter by vmware-monitor's patch-compliance read (2026-08-31).
#: Kept as its own map here rather than derived from per-host rows: vCenter has
#: already classified each host, and re-deriving invents a bucket it never gave.
_BUCKETS = {
    "compliant": "compliant_hosts",
    "non_compliant": "non_compliant_hosts",
    "unavailable": "unavailable_hosts",
    "incompatible": "incompatible_hosts",
}

_STATUS_BUCKET = {
    "COMPLIANT": "compliant",
    "NON_COMPLIANT": "non_compliant",
    "UNAVAILABLE": "unavailable",
    "INCOMPATIBLE": "incompatible",
}

_STAGE_NOTES = {
    "baseline_mode": "The cluster is not managed by a single image; this upgrade path does not apply.",
    "no_hosts": "The cluster has no member hosts, so there is nothing to upgrade yet.",
    "draft_pending": "A draft specification exists and has not been committed.",
    "not_compliant": "At least one host differs from the desired software specification.",
    "compliant": "Every host matches the desired software specification.",
    "unknown": "The stage could not be established from what vCenter returned.",
}


def compliance_buckets(data: Any) -> dict[str, int | None]:
    """Per-bucket host counts; ``None`` wherever this payload did not say."""
    if not isinstance(data, dict):
        return {**{label: None for label in _BUCKETS}, "unknown": None}
    out: dict[str, int | None] = {}
    stated = False
    for label, key in _BUCKETS.items():
        value = data.get(key)
        if isinstance(value, (list, dict)):
            out[label] = len(value)
            stated = True
        else:
            out[label] = None
    # When vCenter enumerates the four buckets it has classified every host it
    # could reach; a host it could not classify appears in none of them, which
    # the compliant-total check downstream catches. So zero here is read, not assumed.
    out["unknown"] = 0 if stated else None
    if stated:
        return out
    hosts = data.get("hosts")
    if not isinstance(hosts, dict):
        return out
    counts = {**{label: 0 for label in _BUCKETS}, "unknown": 0}
    seen = False
    for row in hosts.values():
        if not isinstance(row, dict):
            continue
        status = ""
        for key in ("compliance_status", "status"):
            if key in row:
                status = str(row.get(key) or "")
                break
        else:
            continue
        seen = True
        counts[_STATUS_BUCKET.get(status.upper(), "unknown")] += 1
    return counts if seen else out


def _draft_ids(rows: list[Any]) -> list[str]:
    return [d for d in (lcm.draft_id(row) for row in rows) if d]


def derive_stage(
    *,
    image_mode: bool | None,
    drafts: list[str] | None,
    buckets: dict[str, int | None] | None,
    host_total: int | None,
) -> str:
    """The narrowest stage the reads support."""
    if image_mode is None:
        return "unknown"
    if image_mode is False:
        return "baseline_mode"
    # ``None`` means the draft list could not be read, which is not "no drafts":
    # falling through would let an unreadable endpoint read as compliant.
    if drafts is None:
        return "unknown"
    if drafts:
        return "draft_pending"
    # An empty cluster reports zero compliant hosts, and "0 == 0" would read as
    # a clean bill of health. Read off a live 8.0.3 vCenter: cluster cls01 has
    # no hosts and vLCM answered COMPLIANT with every bucket zero.
    if host_total == 0:
        return "no_hosts"
    if buckets is None:
        return "unknown"
    if (buckets.get("non_compliant") or 0) > 0 or (buckets.get("incompatible") or 0) > 0:
        return "not_compliant"
    settled = all(buckets.get(label) is not None for label in (*_BUCKETS, "unknown"))
    if settled and buckets["unknown"] == 0 and buckets["unavailable"] == 0:
        if host_total is not None and host_total > 0 and buckets["compliant"] == host_total:
            return "compliant"
    return "unknown"


def _last_apply(rest: VsphereRest, cluster_id: str, unmeasured: list[str]) -> dict[str, Any]:
    try:
        data = lcm.get_last_apply_result(rest, cluster_id)
    except RestNotFoundError:
        # vCenter says there is no report: on a cluster never remediated this is
        # an answer, not an unreadable field.
        return {"available": False, "status": "no_report"}
    except RestError:
        unmeasured.append("last_apply")
        return {"available": False, "status": "unmeasured"}
    data = data if isinstance(data, dict) else {}
    return {
        "available": True,
        "status": sanitize(str(data.get("status", "unknown")), 100),
        "end_time": sanitize(str(data.get("end_time", "")), 100) or None,
    }


def measure_upgrade_status(
    *,
    cluster_name: str,
    si: ServiceInstance,
    rest: VsphereRest,
) -> dict[str, Any]:
    """Facts about the cluster's software state now, plus a defensible stage."""
    cluster = resolve_cluster(si, cluster_name)
    cluster_id = cluster_id_of(cluster, cluster_name)

    unmeasured: list[str] = []
    vcenter_version = rest.product_version()
    if vcenter_version is None:
        unmeasured.append("vcenter_version")

    enablement = try_read(lambda: rest_enablement(rest, cluster_id), "image_mode", unmeasured)
    image_mode = lcm.enabled(enablement) if isinstance(enablement, dict) else None
    if image_mode is None and "image_mode" not in unmeasured:
        unmeasured.append("image_mode")

    software = try_read(lambda: rest_software(rest, cluster_id), "desired_image", unmeasured)
    desired_image = lcm.base_image_version(software) if isinstance(software, dict) else None

    draft_rows = try_read(lambda: lcm.list_drafts(rest, cluster_id), "drafts", unmeasured)
    drafts: list[str] | None = None
    if draft_rows is not UNREAD:
        drafts = _draft_ids(draft_rows)

    compliance = try_read(lambda: lcm.get_compliance(rest, cluster_id), "compliance", unmeasured)
    buckets = compliance_buckets(compliance) if compliance is not UNREAD else None
    compliance_out: dict[str, Any] | None = None
    if isinstance(compliance, dict):
        compliance_out = {
            "status": sanitize(str(compliance.get("status", "unknown")), 100),
            "scan_time": sanitize(str(compliance.get("scan_time", "")), 100) or None,
            **buckets,
        }

    host_list = read(lambda: list(cluster.host or []))
    rows: list[dict[str, Any]] = []
    if host_list is not UNREAD:
        for host in host_list:
            row, missing = host_row(host)
            rows.append(row)
            for field in missing:
                if field not in unmeasured:
                    unmeasured.append(field)
    else:
        unmeasured.append("hosts")

    hosts_at_desired = hosts_at_image(rows, desired_image)

    host_total = len(rows) if host_list is not UNREAD else None
    stage = derive_stage(
        image_mode=image_mode,
        drafts=drafts,
        buckets=buckets,
        host_total=host_total,
    )
    last_apply = _last_apply(rest, cluster_id, unmeasured)

    return {
        "cluster": sanitize(cluster.name, 200),
        "cluster_id": cluster_id,
        "vcenter_version": vcenter_version,
        "image_mode": image_mode,
        "desired_image": desired_image,
        "host_count": host_total,
        "hosts": rows,
        "hosts_at_desired_image": hosts_at_desired,
        "compliance": compliance_out,
        "drafts": {"count": len(drafts), "ids": drafts} if drafts is not None else None,
        "last_apply": last_apply,
        "stage": stage,
        "stage_note": _STAGE_NOTES[stage],
        "unmeasured": unmeasured,
        "note": "Status only; nothing was changed.",
    }


__all__ = ["LcmError", "compliance_buckets", "derive_stage", "measure_upgrade_status"]
