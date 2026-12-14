"""Pieces the vLCM read tools share: authored error, tolerant reads, host rows.

vLCM is only partly readable: some fields come over SOAP, some only over the
Automation REST API, and an 8.0 appliance does not implement every 9.x endpoint.
The rule these helpers enforce is the family's: a field that could not be read
is recorded as *unknown* and never quietly dropped, because an absent number
reads exactly like a good one downstream.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from pyVmomi import vim, vmodl
from vmware_policy import sanitize

from vmware_aiops.ops.inventory import find_cluster_by_name
from vmware_aiops.rest.client import RestAuthError, RestError

if TYPE_CHECKING:
    from pyVmomi.vim import ServiceInstance

    from vmware_aiops.rest.client import VsphereRest

#: Returned instead of a value when a SOAP property could not be read.
UNREAD = object()

#: Property reads whose failure means "vCenter did not tell us", not "it broke".
_READ_ERRORS = (vmodl.MethodFault, AttributeError, TypeError)


class LcmError(Exception):
    """An authored error about the cluster or the request itself."""


def read(fn: Callable[[], Any]) -> Any:
    """``fn()``, or :data:`UNREAD` when a SOAP property read fails."""
    try:
        return fn()
    except _READ_ERRORS:
        return UNREAD


def try_read(fn: Callable[[], Any], field: str, unmeasured: list[str]) -> Any:
    """``fn()``, recording ``field`` in ``unmeasured`` when REST says no.

    A permission failure is *not* unmeasured: no retry or later poll will fix
    it, and reporting the field as "unknown" would leave the operator with no
    remedy. It raises with the field named and points at ``access-info``.
    """
    try:
        return fn()
    except RestAuthError as exc:
        raise LcmError(
            f"vCenter refused to read {sanitize(field, 40)} for this cluster: "
            f"{sanitize(str(exc), 400)} Run 'vmware-aiops access-info' to see the "
            "privileges this tool needs."
        ) from exc
    except RestError:
        unmeasured.append(field)
        return UNREAD


def major(version: str | None) -> int | None:
    if not isinstance(version, str):
        return None
    try:
        return int(version.split(".")[0])
    except (ValueError, IndexError):
        return None


def split_image(image_version: str) -> tuple[str, str | None]:
    """Image version → (host ``config.product.version``, ``config.product.build``).

    Two shapes are real and both must map correctly (the first was read off a
    live 8.0.3 depot and the second is what an ISO's own version reports):

    * ``8.0.3-0.35.24280767`` → (``8.0.3``, ``24280767``)
    * ``9.0.2-24500000``     → (``9.0.2``, ``24500000``)

    The build is the last dot segment of the part after the release, never the
    whole of it: comparing ``0.35.24280767`` against a host's ``24280767`` would
    report an upgraded host as not upgraded.
    """
    release, sep, suffix = image_version.partition("-")
    if not sep:
        return image_version, None
    build = suffix.rsplit(".", 1)[-1]
    return release, build or None


def resolve_cluster(si: ServiceInstance, cluster_name: str) -> Any:
    """The cluster, or :class:`LcmError` naming the diagnostic command."""
    cluster = find_cluster_by_name(si, cluster_name)
    if cluster is None:
        raise LcmError(
            f"Cluster '{sanitize(cluster_name, 200)}' not found. Run "
            "'vmware-aiops summary' (MCP: get_cluster_health_summary) to see every "
            "cluster name on this target, then retry with an exact name."
        )
    return cluster


def cluster_id_of(cluster: Any, cluster_name: str) -> str:
    """The MoID the REST paths need, or :class:`LcmError` when it is unreadable."""
    cluster_id = read(lambda: cluster._moId)
    if cluster_id is UNREAD:
        raise LcmError(
            f"Could not read the managed-object id of cluster "
            f"'{sanitize(cluster_name, 200)}'; the REST API needs that id."
        )
    return cluster_id


def hosts_at_image(rows: list[dict[str, Any]], image_version: str | None) -> bool | None:
    """True when every host reports the target release **and build**.

    ``None`` when the answer cannot be established: no target image, no hosts,
    or a host whose version or build could not be read. A host on the same
    release but a different build is on the old image, not the target one, so
    comparing the release alone would report an upgrade as unneeded (and a
    half-finished upgrade as complete).
    """
    if not image_version or not rows:
        return None
    release, build = split_image(image_version)
    if any(row.get("version") is None for row in rows):
        return None
    if build is not None and any(row.get("build") is None for row in rows):
        return None
    return all(
        row["version"] == release and (build is None or row["build"] == build)
        for row in rows
    )


def host_row(host: Any) -> tuple[dict[str, Any], list[str]]:
    """One host's version, maintenance state and VM count; missing → None."""
    unmeasured: list[str] = []
    version = read(lambda: host.config.product.version)
    build = read(lambda: host.config.product.build)
    maintenance = read(lambda: host.runtime.inMaintenanceMode)
    vms = read(lambda: list(host.vm or []))
    if version is UNREAD:
        unmeasured.append("host_versions")
    if build is UNREAD:
        unmeasured.append("host_builds")
    if maintenance is UNREAD:
        unmeasured.append("host_maintenance")
    if vms is UNREAD:
        unmeasured.append("host_vms")

    powered_on: int | None = None
    if vms is not UNREAD:
        powers = [read(lambda v=vm: v.runtime.powerState) for vm in vms]
        if any(p is UNREAD for p in powers):
            unmeasured.append("host_power_states")
        else:
            powered_on = sum(1 for p in powers if p == vim.VirtualMachine.PowerState.poweredOn)

    host_id = read(lambda: host._moId)
    name = read(lambda: host.name)
    return {
        "name": sanitize(name, 200) if name is not UNREAD else None,
        "host_id": host_id if host_id is not UNREAD else None,
        "version": version if version is not UNREAD else None,
        "build": build if build is not UNREAD else None,
        "maintenance_mode": maintenance if maintenance is not UNREAD else None,
        "vm_count": len(vms) if vms is not UNREAD else None,
        "powered_on_vm_count": powered_on,
    }, unmeasured


def rest_base_images(rest: VsphereRest) -> list[dict[str, Any]]:
    from vmware_aiops.rest import lcm

    return lcm.list_base_images(rest)


def rest_enablement(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    from vmware_aiops.rest import lcm

    return lcm.get_enablement(rest, cluster_id)


def rest_software(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    from vmware_aiops.rest import lcm

    return lcm.get_software(rest, cluster_id)
