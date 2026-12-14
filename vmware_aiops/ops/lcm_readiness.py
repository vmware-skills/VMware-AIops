"""Read-only readiness for an ESXi image upgrade (the L1 measurement).

This function changes nothing. It answers: is the pairing (vCenter, cluster,
target image, hosts) actually upgradeable, and what could not be read? The write
path re-runs it and refuses on blockers or unmeasured fields; ``apply`` never
trusts a readiness result from an earlier call.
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
    major,
    read,
    resolve_cluster,
    rest_base_images,
    rest_enablement,
    rest_software,
    try_read,
)
from vmware_aiops.rest import lcm

if TYPE_CHECKING:
    from pyVmomi.vim import ServiceInstance

    from vmware_aiops.rest.client import VsphereRest

MAX_LISTED = 16


# Thin module-level wrappers so tests can replace one REST read without
# standing up the whole client. The paths themselves live in ``rest/lcm.py``.
def _base_images(rest: VsphereRest) -> list[dict[str, Any]]:
    return rest_base_images(rest)


def _enablement(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    return rest_enablement(rest, cluster_id)


def _software(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    return rest_software(rest, cluster_id)


def measure_upgrade_readiness(
    *,
    cluster_name: str,
    image_version: str | None,
    si: ServiceInstance,
    rest: VsphereRest,
) -> dict[str, Any]:
    """What an upgrade to ``image_version`` would touch, and what is unreadable."""
    cluster = resolve_cluster(si, cluster_name)
    cluster_id = cluster_id_of(cluster, cluster_name)

    blockers: list[str] = []
    unmeasured: list[str] = []

    vcenter_version = rest.product_version()
    if vcenter_version is None:
        unmeasured.append("vcenter_version")

    enablement = try_read(lambda: _enablement(rest, cluster_id), "image_mode", unmeasured)
    if enablement is UNREAD:
        image_mode = None
    elif isinstance(enablement, dict):
        image_mode = lcm.enabled(enablement)
        if image_mode is None:
            unmeasured.append("image_mode")
    else:
        image_mode = None
        unmeasured.append("image_mode")

    software = try_read(lambda: _software(rest, cluster_id), "current_image", unmeasured)
    current_image = lcm.base_image_version(software) if isinstance(software, dict) else None

    images = try_read(lambda: _base_images(rest), "depot", unmeasured)
    available: list[str] | None = None
    available_total: int | None = None
    truncated: bool | None = None
    target_present: bool | None = None
    if images is not UNREAD:
        # Membership is decided against the whole depot; truncation only limits
        # what is displayed. Deciding it on the listed page would report an
        # image on page 2 as "not in the depot" and block a valid upgrade.
        all_versions = [
            str(img["version"])
            for img in images
            if isinstance(img.get("version"), str) and img["version"].strip()
        ]
        available_total = len(all_versions)
        truncated = available_total > MAX_LISTED
        available = all_versions[:MAX_LISTED]
        if image_version:
            target_present = image_version in all_versions

    hosts_list: list[Any] = []
    host_list = read(lambda: list(cluster.host or []))
    if host_list is UNREAD:
        unmeasured.append("hosts")
    else:
        hosts_list = host_list

    rows: list[dict[str, Any]] = []
    for host in hosts_list:
        row, missing = host_row(host)
        rows.append(row)
        for field in missing:
            if field not in unmeasured:
                unmeasured.append(field)

    if not hosts_list and host_list is not UNREAD:
        blockers.append(
            f"Cluster '{sanitize(cluster_name, 200)}' has no hosts. Add the ESXi "
            "host(s) with add_cluster_host, then run readiness again."
        )

    if image_mode is False:
        blockers.append(
            f"Cluster '{sanitize(cluster_name, 200)}' is not managed by a single "
            "image (vLCM image mode is off or the cluster is baseline-managed). "
            "Converting a cluster to image mode is a separate, one-way decision; "
            "this upgrade path will not convert it silently."
        )

    target_major = major(image_version)
    vcenter_major = major(vcenter_version)
    if target_major is not None and vcenter_major is not None and target_major > vcenter_major:
        blockers.append(
            f"Target ESXi {sanitize(image_version or '', 60)} is newer than vCenter "
            f"{sanitize(vcenter_version or '', 60)}. vCenter cannot manage or upgrade "
            "to a newer major release: upgrade vCenter first, then retry."
        )

    if target_present is False:
        listed = ", ".join(available[:8]) if available else "none listed"
        blockers.append(
            f"Base image '{sanitize(image_version or '', 80)}' is not in the vCenter "
            f"depot (available: {listed}). Sync the depot or import the offline "
            "bundle in vSphere Client, then retry with the exact version."
        )

    drs_cfg = read(lambda: cluster.configuration.drsConfig)
    drs_enabled = None
    drs_behavior = None
    if drs_cfg is not UNREAD and drs_cfg is not None:
        enabled = read(lambda: drs_cfg.enabled)
        drs_enabled = enabled if enabled is not UNREAD else None
        behavior = read(lambda: drs_cfg.defaultVmBehavior)
        drs_behavior = behavior if behavior is not UNREAD else None
        if drs_enabled is None or drs_behavior is None:
            # A DRS field that could not be read is unknown, not "off": the
            # evacuation blocker below cannot be judged, so the gate must see it.
            unmeasured.append("drs")
    else:
        unmeasured.append("drs")

    powered_on = sum(
        row["powered_on_vm_count"] or 0
        for row in rows
        if row["powered_on_vm_count"] is not None
    )
    power_known = all(row["powered_on_vm_count"] is not None for row in rows)
    if drs_enabled is False and power_known and powered_on > 0:
        blockers.append(
            f"DRS is disabled and {powered_on} VM(s) are powered on. A cluster "
            "remediation cannot evacuate them automatically; enable DRS or move "
            "or power off the VMs before retrying."
        )

    ha = None
    das = read(lambda: cluster.configuration.dasConfig)
    if das is not UNREAD and das is not None:
        enabled = read(lambda: das.enabled)
        ha = enabled if enabled is not UNREAD else None
    if ha is None:
        unmeasured.append("ha")

    vsan = None
    cfg_ex = read(lambda: cluster.configurationEx)
    if cfg_ex is not UNREAD and cfg_ex is not None:
        info = read(lambda: cfg_ex.vsanConfigInfo)
        if info is not UNREAD and info is not None:
            enabled = read(lambda: info.enabled)
            vsan = enabled if enabled is not UNREAD else None
    if vsan is None:
        unmeasured.append("vsan")

    all_at_target = hosts_at_image(rows, image_version)

    if all_at_target:
        note = (
            f"All {len(rows)} host(s) are already at {sanitize(image_version or '', 80)}; "
            "there is nothing to upgrade. Readiness only changed nothing."
        )
    else:
        note = "Readiness only; nothing was changed. Pass the exact target version to plan an upgrade."

    return {
        "cluster": sanitize(cluster.name, 200),
        "cluster_id": cluster_id,
        "vcenter_version": vcenter_version,
        "target_image": image_version,
        "image_mode": image_mode,
        "current_image": current_image,
        "host_count": len(rows) if host_list is not UNREAD else None,
        "hosts": rows,
        "all_at_target": all_at_target,
        "drs": {"enabled": drs_enabled, "behavior": drs_behavior},
        "ha_enabled": ha,
        "vsan": vsan,
        "depot": {
            "target_present": target_present,
            "available_versions": available,
            "available_total": available_total,
            "truncated": truncated,
        },
        "note": note,
        "blockers": blockers,
        "unmeasured": unmeasured,
    }


__all__ = ["LcmError", "measure_upgrade_readiness"]
