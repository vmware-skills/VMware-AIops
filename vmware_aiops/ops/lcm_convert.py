"""Convert a baseline-managed cluster to single-image (image mode) management.

Enabling image mode is not an upgrade step: it replaces how the cluster's hosts
are updated. The tool previews by default, then runs vCenter's own prerequisite
check and refuses to enable unless that report is readable **and** clean. An
unreadable check report is not a pass — this endpoint has not been exercised
against a live vCenter by this tool yet, so "cannot read" and "no problems" must
not look the same.

The mode change is not undone by this tool, and vSphere 9.x no longer offers
baseline management to return to.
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
    major,
    read,
    resolve_cluster,
    try_read,
)
from vmware_aiops.ops.lcm_mgmt import wait_task
from vmware_aiops.rest import lcm
from vmware_aiops.rest.client import RestError, RestNotFoundError

if TYPE_CHECKING:
    from pyVmomi.vim import ServiceInstance

    from vmware_aiops.rest.client import VsphereRest

ENABLE_TOOL = "enable_lcm_image_mode"

#: Documented ``Software.Status`` values for the check report.
_BLOCKING = {"ERROR", "TIMEOUT", "RETRY"}
_ADVISORY = {"OK", "WARNING"}

#: Smallest host version that can be managed by a single image.
_MIN_HOST_MAJOR = 7


# Thin module-level wrappers so tests can replace one REST call without a client.
def _enablement(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    return lcm.get_enablement(rest, cluster_id)


def _check_enablement(rest: VsphereRest, cluster_id: str) -> str | None:
    return lcm.check_enablement(rest, cluster_id)


def _last_check_result(rest: VsphereRest, cluster_id: str) -> Any:
    return lcm.get_last_check_result(rest, cluster_id)


def _enable_software(rest: VsphereRest, cluster_id: str) -> str | None:
    return lcm.enable_software(rest, cluster_id)


def measure_conversion(
    si: ServiceInstance, rest: VsphereRest, *, cluster_name: str
) -> dict[str, Any]:
    """What enabling image mode would do, and what could not be read."""
    cluster = resolve_cluster(si, cluster_name)
    cluster_id = cluster_id_of(cluster, cluster_name)

    blockers: list[str] = []
    unmeasured: list[str] = []

    vcenter_version = rest.product_version()

    enablement = try_read(lambda: _enablement(rest, cluster_id), "image_mode", unmeasured)
    image_mode: bool | None = None
    if enablement is not UNREAD:
        image_mode = lcm.enabled(enablement)
        if image_mode is None:
            unmeasured.append("image_mode")
    if image_mode is True:
        blockers.append(
            f"Cluster '{sanitize(cluster_name, 200)}' is already managed by a single "
            "image; enabling image mode again would change nothing."
        )

    hosts_list: list[Any] = []
    host_list = read(lambda: list(cluster.host or []))
    if host_list is UNREAD:
        unmeasured.append("hosts")
    else:
        hosts_list = host_list

    rows: list[dict[str, Any]] = []
    old_hosts: list[str] = []
    for host in hosts_list:
        row, missing = host_row(host)
        rows.append(row)
        for field in missing:
            if field not in unmeasured:
                unmeasured.append(field)
        host_major = major(row.get("version"))
        if host_major is not None and host_major < _MIN_HOST_MAJOR:
            old_hosts.append(row.get("name") or row.get("host_id") or "a host")

    if not hosts_list and host_list is not UNREAD:
        blockers.append(
            f"Cluster '{sanitize(cluster_name, 200)}' has no hosts. Image mode is "
            "enabled on a cluster of hosts; add the host(s) with add_cluster_host, "
            "then retry."
        )
    if old_hosts:
        blockers.append(
            "These hosts are older than ESXi "
            f"{_MIN_HOST_MAJOR}.0 and cannot be managed by a single image: "
            + ", ".join(sanitize(name, 80) for name in old_hosts[:8])
        )

    return {
        "cluster": sanitize(cluster.name, 200),
        "cluster_id": cluster_id,
        "vcenter_version": vcenter_version,
        "image_mode": image_mode,
        "host_count": len(rows) if host_list is not UNREAD else None,
        "hosts": rows,
        "irreversible": (
            "Enabling image mode replaces the cluster's baseline-based update "
            "management with a single desired image. This tool does not undo it, "
            "and vSphere 9.x has no baseline management to return to."
        ),
        "blockers": blockers,
        "unmeasured": unmeasured,
        "note": "Preview only; nothing was changed. Confirm re-runs all of this.",
    }


def _localized(value: Any, *, limit: int = 300) -> str | None:
    """A string, or the ``default_message`` of a documented LocalizableMessage."""
    if isinstance(value, str) and value.strip():
        return sanitize(value.strip(), limit)
    if isinstance(value, dict):
        for field in ("default_message", "message", "description"):
            text = value.get(field)
            if isinstance(text, str) and text.strip():
                return sanitize(text.strip(), limit)
    return None


def _messages(row: dict[str, Any]) -> list[str]:
    """Every issue's text, plus its documented resolution hint when present."""
    out: list[str] = []
    for key in ("issues", "check_issues"):
        rows = row.get(key)
        if rows is None:
            continue
        if not isinstance(rows, list):
            raise ValueError(key)
        for issue in rows:
            if not isinstance(issue, dict):
                raise ValueError(key)
            text = _localized(issue.get("default_message"))
            text = text or _localized(issue.get("message")) or _localized(
                issue.get("description")
            )
            resolution = _localized(issue.get("resolution"))
            if resolution:
                text = f"{text or '(no message)'} — fix: {resolution}"
            out.append(text or "(no message)")
    return out


def _check_name(spec: Any) -> str:
    """The check's name: a string, or a LocalizableMessage object."""
    if isinstance(spec, dict):
        return _localized(spec.get("name"), limit=120) or _localized(
            spec.get("description"), limit=120
        ) or ""
    return _localized(spec, limit=120) or ""


def check_report(report: Any) -> dict[str, Any]:
    """Interpret a finished enablement check. Unreadable is never a pass.

    Accepts either a CIS task body (whose result may be absent — the check
    operation is documented to return only a task id) or the report itself
    from ``.../software/reports/last-check-result``. The documented report
    carries ``entity_results``; a bare list of entity rows is tolerated because
    that is how the sibling reports have been observed. Every row has a status
    (OK/WARNING/TIMEOUT/ERROR/RETRY) and a ``check_statuses`` list. ``RETRY`` is
    not clean: it says an intermittent error occurred and the check should be
    run again, so it blocks like an error rather than passing.
    """
    if isinstance(report, dict) and ("result" in report or "data" in report):
        result: Any = lcm.task_result(report)
    else:
        result = report
    if isinstance(result, dict):
        raw = result.get("entity_results")
        if raw is None:
            raw = result.get("checks", result.get("items"))
    elif isinstance(result, list):
        raw = result
    else:
        raw = None
    if not isinstance(raw, list) or not raw:
        # An empty list is not a clean report: nothing was checked, so there is
        # nothing to conclude. Only a report that names at least one entity and
        # its checks can pass this gate.
        return {"interpretable": False, "blocking": [], "warnings": []}

    blocking: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    unparsed = False
    for entity in raw:
        if not isinstance(entity, dict):
            unparsed = True
            continue
        label = sanitize(
            str(entity.get("host") or entity.get("cluster") or entity.get("type") or "cluster"),
            80,
        )
        status = str(entity.get("status") or "").strip().upper()
        if status not in _BLOCKING | _ADVISORY:
            unparsed = True
            continue
        checks = entity.get("check_statuses")
        if not isinstance(checks, list):
            unparsed = True
            continue
        if status == "OK" and not checks:
            # "OK" says every check passed; with no checks named, nothing was
            # actually verified, which is not the same answer as "clean".
            unparsed = True
            continue
        entity_blocking: list[dict[str, str]] = []
        entity_warnings: list[dict[str, str]] = []

        for check in checks:
            if not isinstance(check, dict):
                unparsed = True
                break
            check_status = str(check.get("status") or "").strip().upper()
            if check_status not in _BLOCKING | _ADVISORY:
                unparsed = True
                break
            spec = check.get("check")
            name = _check_name(spec) or "a check"
            try:
                said = _messages(check)
            except ValueError:
                unparsed = True
                break
            text = f"{label}: {name}: {check_status}" + (
                f" — {'; '.join(said)}" if said else ""
            )
            if check_status in _BLOCKING:
                entity_blocking.append(
                    {"severity": check_status, "message": sanitize(text, 300)}
                )
            elif check_status == "WARNING":
                entity_warnings.append(
                    {"severity": check_status, "message": sanitize(text, 300)}
                )

        # An entity-level status only gets its own row when no nested check
        # explained it; otherwise the nested rows carry both the severity and
        # the detail, and repeating the status would double-count one issue.
        if status in _BLOCKING and not entity_blocking:
            entity_blocking.append(
                {"severity": status, "message": f"{label}: check status {status}"}
            )
        elif status == "WARNING" and not entity_warnings:
            entity_warnings.append(
                {"severity": status, "message": f"{label}: check status WARNING"}
            )
        blocking.extend(entity_blocking)
        warnings.extend(entity_warnings)

    if unparsed:
        return {"interpretable": False, "blocking": [], "warnings": []}
    return {"interpretable": True, "blocking": blocking, "warnings": warnings}


def enable_image_mode(
    si: ServiceInstance,
    rest: VsphereRest,
    *,
    cluster_name: str,
    confirm: bool = False,
    wait_seconds: float = 180.0,
) -> dict[str, Any]:
    """Preview, or run the prerequisite check and enable single-image management."""
    radius = measure_conversion(si, rest, cluster_name=cluster_name)
    if not confirm:
        return preview(radius)

    refuse_on(radius, ENABLE_TOOL)
    cluster_id = radius["cluster_id"]

    check_task = _check_enablement(rest, cluster_id)
    if not check_task:
        raise LcmError(
            "vCenter did not return a task id for the enablement check, so its "
            "outcome cannot be read. Nothing was enabled; inspect the cluster in "
            "vSphere Client before retrying."
        )
    check_result = wait_task(
        rest,
        check_task,
        what="enablement check",
        timeout=wait_seconds,
        nothing="Nothing was enabled by that check",
    )
    report = check_report(check_result)
    if not report["interpretable"]:
        # The check operation is documented to return only a task id, so the
        # verdict is read from vCenter's own last-check-result report instead.
        try:
            report = check_report(_last_check_result(rest, cluster_id))
        except RestNotFoundError:
            report = {"interpretable": False, "blocking": [], "warnings": []}
    if not report["interpretable"]:
        raise LcmError(
            "The enablement check finished but its result could not be read, so "
            "this tool cannot tell whether image mode can be enabled safely. "
            "Nothing was enabled. Inspect the check result in vSphere Client; if "
            "it is clean, enable image mode there, and report the report's shape "
            "so this gate can learn it."
        )
    if report["blocking"]:
        details = "; ".join(issue["message"] for issue in report["blocking"][:5])
        raise LcmError(
            f"The enablement check reported {len(report['blocking'])} blocking "
            f"issue(s): {details}. Nothing was enabled. Resolve them, then retry."
        )

    enable_task = _enable_software(rest, cluster_id)
    if not enable_task:
        raise LcmError(
            "vCenter did not return a task id when image mode was enabled. The "
            "mode may or may not have changed; read the cluster in vSphere Client "
            "before doing anything else."
        )
    wait_task(
        rest,
        enable_task,
        what="image-mode enable",
        timeout=wait_seconds,
        nothing="Nothing was enabled by that step",
    )

    try:
        state = lcm.enabled(_enablement(rest, cluster_id))
    except RestError as exc:
        raise LcmError(
            "The enable task finished, but the cluster's image-mode state could "
            f"not be read afterwards ({sanitize(str(exc), 240)}). Treat the mode "
            "as unverified: open the cluster in vSphere Client before retrying."
        ) from exc
    if state is not True:
        raise LcmError(
            "The enable task finished, but vCenter does not report the cluster as "
            f"image-managed afterwards (state: {state!s}). Read the cluster in "
            "vSphere Client before retrying; do not assume the conversion worked."
        )

    return {
        "action": "image_mode_enabled",
        "cluster": radius.get("cluster"),
        "cluster_id": sanitize(cluster_id, 80),
        "check_task": sanitize(check_task, 80),
        "enable_task": sanitize(enable_task, 80),
        "check_warnings": report["warnings"],
        "note": (
            "Image mode is enabled. No host was rebooted by this call. Set a "
            "desired image next with create_esxi_upgrade_draft, then "
            "apply_esxi_upgrade."
        ),
    }


__all__ = ["ENABLE_TOOL", "check_report", "enable_image_mode", "measure_conversion"]
