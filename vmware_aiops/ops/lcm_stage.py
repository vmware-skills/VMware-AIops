"""Pre-stage an upgrade image onto hosts, without remediation.

Staging only downloads the payload vLCM would install later. It puts no host in
maintenance mode and reboots nothing, so it is a write but not a destructive
one. It still previews by default, because it consumes host disk and bandwidth
and only makes sense for the cluster's *current* desired image.

The REST operation is ``?action=stage``; the tool is named verb-first
(``push_esxi_upgrade_image``) to satisfy the family naming gate.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from vmware_policy import sanitize

from vmware_aiops.ops.gate import preview, refuse_on
from vmware_aiops.ops.lcm_common import (
    UNREAD,
    LcmError,
    cluster_id_of,
    host_row,
    hosts_at_image,
    read,
    resolve_cluster,
    try_read,
)
from vmware_aiops.rest import lcm

if TYPE_CHECKING:
    from pyVmomi.vim import ServiceInstance

    from vmware_aiops.rest.client import VsphereRest

PUSH_TOOL = "push_esxi_upgrade_image"


# Thin module-level wrappers so tests can replace one REST call without a client.
def _enablement(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    return lcm.get_enablement(rest, cluster_id)


def _software(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    return lcm.get_software(rest, cluster_id)


def _stage_software(
    rest: VsphereRest, cluster_id: str, *, hosts: list[str] | None
) -> str | None:
    return lcm.stage_software(rest, cluster_id, hosts=hosts)


def measure_stage(
    si: ServiceInstance,
    rest: VsphereRest,
    *,
    cluster_name: str,
    image_version: str,
) -> dict[str, Any]:
    """What staging ``image_version`` would download, and what is unreadable."""
    cluster = resolve_cluster(si, cluster_name)
    cluster_id = cluster_id_of(cluster, cluster_name)

    blockers: list[str] = []
    unmeasured: list[str] = []

    enablement = try_read(lambda: _enablement(rest, cluster_id), "image_mode", unmeasured)
    image_mode: bool | None = None
    if enablement is not UNREAD:
        image_mode = lcm.enabled(enablement)
        if image_mode is None:
            unmeasured.append("image_mode")
    if image_mode is False:
        blockers.append(
            f"Cluster '{sanitize(cluster_name, 200)}' is not managed by a single "
            "image; there is no image for vLCM to stage. Convert it first."
        )

    software = try_read(lambda: _software(rest, cluster_id), "desired_image", unmeasured)
    desired = lcm.base_image_version(software) if isinstance(software, dict) else None
    if software is not UNREAD and desired is None:
        unmeasured.append("desired_image")
    elif desired != image_version:
        blockers.append(
            f"The cluster's desired image is {sanitize(desired, 80)}, not the "
            f"requested {sanitize(image_version, 80)}. Staging downloads the "
            "cluster's committed image; commit the requested image first with "
            "apply_esxi_upgrade, then stage it."
        )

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
            f"Cluster '{sanitize(cluster_name, 200)}' has no hosts, so there is "
            "nothing to stage onto."
        )

    at_target = hosts_at_image(rows, image_version)
    if at_target is True:
        blockers.append(
            f"Every host already reports {sanitize(image_version, 80)}; there is "
            "nothing to stage."
        )

    return {
        "cluster": sanitize(cluster.name, 200),
        "cluster_id": sanitize(cluster_id, 80),
        "target_image": sanitize(image_version, 80),
        "desired_image": sanitize(desired, 80) if desired else None,
        "image_mode": image_mode,
        "host_count": len(rows) if host_list is not UNREAD else None,
        "hosts": rows,
        "blockers": blockers,
        "unmeasured": unmeasured,
        "note": (
            "Staging only downloads the image payload onto hosts. No host enters "
            "maintenance mode and no host is rebooted."
        ),
    }


def _unknown_hosts(rows: list[dict[str, Any]], hosts: list[str]) -> list[str]:
    known = {row.get("host_id") for row in rows if row.get("host_id")}
    return [host for host in hosts if host not in known]


def push_upgrade_image(
    si: ServiceInstance,
    rest: VsphereRest,
    *,
    cluster_name: str,
    image_version: str,
    confirm: bool = False,
    hosts: list[str] | None = None,
) -> dict[str, Any]:
    """Preview, or start the staging task for hosts that vLCM will download onto."""
    radius = measure_stage(
        si, rest, cluster_name=cluster_name, image_version=image_version
    )
    if hosts is not None and not hosts:
        radius["blockers"].append(
            "hosts was an empty list. Omit it to stage onto every host in the "
            "cluster; an empty selection would stage onto none and still return a "
            "started task."
        )
    if hosts is not None and hosts:
        rows = radius.get("hosts") or []
        if radius.get("host_count") is None or any(
            row.get("host_id") is None for row in rows
        ):
            # An unreadable host list cannot prove the ids are members; saying
            # they are not would turn "cannot tell" into "wrong cluster".
            # The requested ids cannot be checked against a host whose id could
            # not be read; that is unknown, not a mismatch.
            radius["unmeasured"].append("host_ids")
        else:
            unknown = _unknown_hosts(rows, hosts)
            if unknown:
                radius["blockers"].append(
                    "These host ids are not members of the cluster: "
                    + ", ".join(sanitize(host, 80) for host in unknown[:8])
                    + ". Use the host_id values from get_esxi_upgrade_readiness."
                )
    if not confirm:
        return preview(radius)

    refuse_on(radius, PUSH_TOOL)
    cluster_id = radius["cluster_id"]
    stage_task = _stage_software(rest, cluster_id, hosts=hosts)
    if not stage_task:
        raise LcmError(
            "vCenter did not return a task id for staging, so it may not have "
            "started. Check the hosts before retrying; staging does not change "
            "the cluster's desired image."
        )

    return {
        "action": "stage_started",
        "cluster": radius.get("cluster"),
        "cluster_id": sanitize(cluster_id, 80),
        "target_image": sanitize(image_version, 80),
        "stage_task": sanitize(stage_task, 80),
        "hosts": [sanitize(host, 80) for host in hosts] if hosts else None,
        "note": (
            "The staging task was started and was not waited on. Staging changes "
            "no desired image and reboots nothing; a task that ends as success "
            "only means the payload is cached, not that an upgrade happened."
        ),
    }


__all__ = ["PUSH_TOOL", "measure_stage", "push_upgrade_image"]
