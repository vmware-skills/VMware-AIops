"""vLCM (vSphere Lifecycle Manager): depot images, readiness, status, upgrade.

The three reads exist so an operator can see what is possible and what state the
cluster is in *before* choosing it. ``create_esxi_upgrade_draft`` creates a draft
but changes no desired state; ``push_esxi_upgrade_image`` only pre-downloads the
committed image. ``apply_esxi_upgrade`` commits and reboots hosts, and
``enable_lcm_image_mode`` replaces the cluster's update management, so those two
take confirmation gates.
"""

from typing import Optional

from vmware_policy import sanitize, vmware_tool

from vmware_aiops.mcp_server._shared import _get_connection, mcp, tool_errors
from vmware_aiops.rest.targets import rest_for_name

_READ_ONLY = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}

#: Prepares a server-side draft; no desired state changes, so no confirm gate.
_ADDITIVE = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": True,
}

#: Commits a desired image and reboots hosts; irreversible in practice.
_DESTRUCTIVE = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": True,
}


def _image_summary(row: dict) -> dict:
    """The fields an operator chooses a base image by, sanitised and capped."""
    return {
        "version": sanitize(str(row.get("version")), 100) if row.get("version") else None,
        "display_name": sanitize(str(row.get("display_name") or row.get("name") or ""), 200)
        or None,
        "release_date": sanitize(str(row.get("release_date") or ""), 60) or None,
        "category": sanitize(str(row.get("category") or ""), 60) or None,
    }


@mcp.tool(annotations=_READ_ONLY)
@vmware_tool(risk_level="low")
@tool_errors("dict")
def list_lcm_base_images(target: Optional[str] = None) -> dict:
    """[READ] List the ESXi base images available in the vCenter lifecycle depot.

    Start here before any upgrade: an image that is not in this list cannot be
    chosen, and readiness will report it as a blocker. The depot syncs from
    VMware's online source or holds images imported offline, so an empty or
    stale list means the depot needs a sync or an offline bundle import in
    vSphere Client — there is no tool here that syncs it on its own.

    Args:
        target: vCenter target name from config.yaml; omit to use the default target.

    Returns:
        Dict with target, vcenter_version, count, base_images (version,
        display_name, release_date, category) and a note. Errors return a dict
        with "error" + hint.
    """
    from vmware_aiops.rest import lcm

    rest = rest_for_name(target)
    images = lcm.list_base_images(rest)
    return {
        "vcenter_version": rest.product_version(),
        "count": len(images),
        "base_images": [_image_summary(row) for row in images[:100]],
        "note": "Read-only; an image must be in this depot before a cluster can be upgraded to it.",
    }


@mcp.tool(annotations=_READ_ONLY)
@vmware_tool(risk_level="low")
@tool_errors("dict")
def get_esxi_upgrade_readiness(
    cluster: str,
    image_version: Optional[str] = None,
    target: Optional[str] = None,
) -> dict:
    """[READ] Can this cluster be upgraded to this ESXi image, and what blocks it?

    Read-only and it never refuses: it returns blockers and unmeasured fields
    for a human (or an agent) to act on. A field it could not read is listed in
    "unmeasured" and is never reported as fine. Omit image_version to see the
    cluster's current image, hosts and available depot versions without judging
    a target.

    Checks: single-image (image mode) management, target newer than the
    vCenter major version, target present in the depot, hosts present, and DRS
    with powered-on VMs (a cluster-wide remediation needs evacuation).

    Args:
        cluster: Exact cluster name on the target.
        image_version: Target base-image version as listed by list_lcm_base_images
            (e.g. "9.0.2-24500000"). Omit to inspect without choosing one.
        target: vCenter target name from config.yaml; omit to use the default target.

    Returns:
        Dict with cluster, cluster_id, vcenter_version, target_image, image_mode,
        current_image, hosts (version/build/maintenance/VM counts), all_at_target,
        drs, ha_enabled, vsan, depot (target_present, available_versions),
        blockers and unmeasured. Nothing is changed.
    """
    from vmware_aiops.ops.lcm_readiness import measure_upgrade_readiness

    si = _get_connection(target)
    rest = rest_for_name(target)
    return measure_upgrade_readiness(
        cluster_name=cluster, image_version=image_version, si=si, rest=rest
    )


@mcp.tool(annotations=_READ_ONLY)
@vmware_tool(risk_level="low")
@tool_errors("dict")
def get_esxi_upgrade_status(cluster: str, target: Optional[str] = None) -> dict:
    """[READ] Where does this cluster's software state stand right now?

    Derived from vCenter on every call — drafts, the desired image, per-host
    compliance and the last remediation report — so it also sees work another
    operator started. Nothing is cached in a local file and nothing is changed.

    "stage" is narrow on purpose: baseline_mode, draft_pending, not_compliant,
    compliant, or unknown. A cluster whose compliance could not be read reports
    unknown, never compliant; check "unmeasured" before trusting a quiet answer.

    Args:
        cluster: Exact cluster name on the target.
        target: vCenter target name from config.yaml; omit to use the default target.

    Returns:
        Dict with cluster, cluster_id, vcenter_version, image_mode,
        desired_image, hosts, hosts_at_desired_image, compliance (per-bucket
        host counts, scan_time), drafts, last_apply, stage, stage_note and
        unmeasured.
    """
    from vmware_aiops.ops.lcm_status import measure_upgrade_status

    si = _get_connection(target)
    rest = rest_for_name(target)
    return measure_upgrade_status(cluster_name=cluster, si=si, rest=rest)


@mcp.tool(annotations=_ADDITIVE)
@vmware_tool(risk_level="medium")
@tool_errors("dict")
def create_esxi_upgrade_draft(
    cluster: str,
    image_version: str,
    target: Optional[str] = None,
) -> dict:
    """[WRITE] Prepare an ESXi image upgrade by creating and scanning a draft.

    This changes NO desired state and reboots nothing. It re-measures readiness
    first and refuses on any blocker or unreadable field, then creates a draft
    from the cluster's current desired software (existing add-ons and components
    are preserved), points it at image_version, and starts validate and scan
    tasks. A failure after the draft exists deletes it; if that deletion also
    fails the error names the draft that remains.

    The draft is what apply_esxi_upgrade needs. Check its scan result with
    get_esxi_upgrade_status before applying.

    Args:
        cluster: Exact cluster name on the target.
        image_version: Exact base-image version from list_lcm_base_images.
        target: vCenter target name from config.yaml; omit to use the default target.

    Returns:
        Dict with action, cluster, cluster_id, draft, target_image,
        validate_task, scan_task and a note. Errors return a dict with
        "error" + hint.
    """
    from vmware_aiops.ops.lcm_mgmt import prepare_upgrade

    si = _get_connection(target)
    rest = rest_for_name(target)
    return prepare_upgrade(
        si, rest, cluster_name=cluster, image_version=image_version
    )


@mcp.tool(annotations=_DESTRUCTIVE)
@vmware_tool(risk_level="critical")
@tool_errors("dict")
def apply_esxi_upgrade(
    cluster: str,
    image_version: str,
    confirm: bool = False,
    accept_eula: bool = False,
    draft_id: Optional[str] = None,
    hosts: Optional[list[str]] = None,
    target: Optional[str] = None,
) -> dict:
    """[WRITE] Commit a prepared image and remediate the cluster's hosts.

    Without confirm=True this only previews: it returns blast_radius (affected
    hosts and their VMs, scan/draft state, blockers, unmeasured fields) and
    changes nothing. Show that to the user. Do not set confirm=True because the
    user asked for an upgrade earlier: they have not seen the preview.

    confirm=True ALSO requires accept_eula=True. The caller accepts VMware's
    EULA explicitly; this tool never accepts it on anyone's behalf.

    Confirmed execution re-measures, refuses on blockers or unmeasured fields,
    rescans the draft, waits for the scan, commits (which changes the cluster's
    DESIRED image), then starts remediation and returns its task id without
    waiting. A failed remediation does NOT roll back; a commit that succeeds
    without a readable commit id stops before apply with that exact warning.
    A task that ends as success does not mean every host upgraded — read the
    per-host last-apply result with get_esxi_upgrade_status.

    Args:
        cluster: Exact cluster name on the target.
        image_version: The exact image the prepared draft targets.
        confirm: False (default) previews and changes nothing; True executes.
        accept_eula: Must be True when confirm=True; otherwise the call is refused.
        draft_id: Draft from create_esxi_upgrade_draft. Omit only when exactly one draft exists.
        hosts: Optional host morefs to remediate; omit for every host in the cluster.
        target: vCenter target name from config.yaml; omit to use the default target.

    Returns:
        A preview dict (action, blast_radius, hint) or, after execution, a dict
        with action=apply_started, commit, commit_task, apply_task and a note.
    """
    from vmware_aiops.ops.lcm_mgmt import apply_upgrade

    si = _get_connection(target)
    rest = rest_for_name(target)
    return apply_upgrade(
        si,
        rest,
        cluster_name=cluster,
        image_version=image_version,
        confirm=confirm,
        accept_eula=accept_eula,
        draft_id=draft_id,
        hosts=hosts,
    )


@mcp.tool(annotations=_ADDITIVE)
@vmware_tool(risk_level="medium")
@tool_errors("dict")
def push_esxi_upgrade_image(
    cluster: str,
    image_version: str,
    confirm: bool = False,
    hosts: Optional[list[str]] = None,
    target: Optional[str] = None,
) -> dict:
    """[WRITE] Pre-stage an already committed image onto the cluster's hosts.

    Staging only downloads the image payload vLCM would install later: no host
    enters maintenance mode and no host reboots, and the desired image does not
    change. Without confirm=True this only previews (blast_radius) and changes
    nothing; show the preview before re-running with confirm=True.

    The image must be the cluster's CURRENT desired image. It is deliberately
    not a way to stage a draft: an uncommitted draft has no commit to download,
    and committing without applying leaves the cluster non-compliant. Confirm
    re-measures and refuses on blockers or unreadable fields, then starts the
    staging task and returns its id without waiting — a started task is not
    proof that the payload is cached.

    Args:
        cluster: Exact cluster name on the target.
        image_version: The image the cluster is already committed to.
        confirm: False (default) previews and changes nothing; True stages.
        hosts: Optional host morefs (from get_esxi_upgrade_readiness); omit for every host.
        target: vCenter target name from config.yaml; omit to use the default target.

    Returns:
        A preview dict (action, blast_radius, hint), or after execution a dict
        with action=stage_started, stage_task, hosts and a note.
    """
    from vmware_aiops.ops.lcm_stage import push_upgrade_image

    si = _get_connection(target)
    rest = rest_for_name(target)
    return push_upgrade_image(
        si,
        rest,
        cluster_name=cluster,
        image_version=image_version,
        confirm=confirm,
        hosts=hosts,
    )


@mcp.tool(annotations=_DESTRUCTIVE)
@vmware_tool(risk_level="high")
@tool_errors("dict")
def enable_lcm_image_mode(
    cluster: str,
    confirm: bool = False,
    target: Optional[str] = None,
) -> dict:
    """[WRITE] Convert a baseline-managed cluster to single-image (image mode).

    This is not an upgrade: it replaces how the cluster is updated. It is a
    separate, near-irreversible decision that this tool will not undo, and
    vSphere 9.x has no baseline management to go back to.

    Without confirm=True this only previews (blast_radius: hosts, current mode,
    blockers, unreadable fields) and changes nothing; show that to the user.
    Confirm re-measures, refuses on blockers or unreadable fields, runs the
    vCenter prerequisite check, and refuses to enable unless that report is
    readable and clean — an unreadable report is not a pass. After the enable
    task, it re-reads the mode and fails loudly if vCenter does not report the
    cluster as image-managed.

    Args:
        cluster: Exact cluster name on the target.
        confirm: False (default) previews and changes nothing; True executes.
        target: vCenter target name from config.yaml; omit to use the default target.

    Returns:
        A preview dict (action, blast_radius, hint), or after execution a dict
        with action=image_mode_enabled, cluster, cluster_id, check_task,
        enable_task, check_warnings (non-blocking advisories, may be empty) and
        a note.
    """
    from vmware_aiops.ops.lcm_convert import enable_image_mode

    si = _get_connection(target)
    rest = rest_for_name(target)
    return enable_image_mode(si, rest, cluster_name=cluster, confirm=confirm)
