"""The ESXi upgrade write path: prepare a draft, then commit and apply it.

Nothing here is a policy or a presentation layer. The safety properties live in
two places and are deliberately visible from this file:

* ``prepare`` re-measures before it writes and refuses on any blocker or
  unmeasured field. It changes no desired state: a draft, its base image, a
  validate task and a scan task only. If any step fails the draft is deleted,
  and a delete that also fails is reported rather than hidden.
* ``apply`` re-measures again, refuses unless the caller explicitly accepted the
  EULA, proves the draft is the one that targets the requested image, and
  rescans that draft before committing. Commit changes the cluster's desired
  image; apply reboots hosts. Both happen inside one confirmed call, because a
  commit without an apply leaves the cluster permanently non-compliant.

Task statuses are read, not assumed: a task id is not a success, and a commit
task that succeeds without a readable commit id stops the flow with an explicit
"desired state may have changed" message instead of guessing.
"""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Any

from vmware_policy import sanitize

from vmware_aiops.ops.gate import GateRefusedError, preview, refuse_on
from vmware_aiops.ops.lcm_common import UNREAD, LcmError, try_read
from vmware_aiops.ops.lcm_readiness import measure_upgrade_readiness
from vmware_aiops.rest import lcm
from vmware_aiops.rest.client import RestError

if TYPE_CHECKING:
    from pyVmomi.vim import ServiceInstance

    from vmware_aiops.rest.client import VsphereRest

#: States a CIS task reports while it is still doing something.
_RUNNING = {"RUNNING", "QUEUED", "IN_PROGRESS", "STARTED", "PENDING"}
#: States that mean the task finished successfully.
_OK = {"SUCCEEDED", "SUCCESS", "COMPLETED", "COMPLETE", "FINISHED"}
#: States that mean it will not finish successfully.
_FAILED = {"FAILED", "FAILURE", "ERROR", "CANCELLED", "CANCELED", "TIMEOUT", "TIMED_OUT"}

#: Default wait for commit/scan task completion. Long remediation is never waited
#: on: apply returns its task id to the status tool.
_WAIT_SECONDS = 180.0
_POLL_SECONDS = 2.0

PREPARE_TOOL = "create_esxi_upgrade_draft"
APPLY_TOOL = "apply_esxi_upgrade"


# Thin module-level wrappers: tests replace one REST call without a client.
def _create_draft(rest: VsphereRest, cluster_id: str) -> str | None:
    return lcm.create_draft(rest, cluster_id)


def _get_draft(rest: VsphereRest, cluster_id: str, draft: str) -> dict[str, Any]:
    return lcm.get_draft(rest, cluster_id, draft)


def _list_drafts(rest: VsphereRest, cluster_id: str) -> list[Any]:
    return lcm.list_drafts(rest, cluster_id)


def _set_base_image(rest: VsphereRest, cluster_id: str, draft: str, version: str) -> None:
    lcm.set_base_image(rest, cluster_id, draft, version)


def _validate_draft(rest: VsphereRest, cluster_id: str, draft: str) -> str | None:
    return lcm.validate_draft(rest, cluster_id, draft)


def _scan_draft(rest: VsphereRest, cluster_id: str, draft: str) -> str | None:
    return lcm.scan_draft(rest, cluster_id, draft)


def _commit_draft(rest: VsphereRest, cluster_id: str, draft: str) -> str | None:
    return lcm.commit_draft(rest, cluster_id, draft)


def _delete_draft(rest: VsphereRest, cluster_id: str, draft: str) -> None:
    lcm.delete_draft(rest, cluster_id, draft)


def _apply_software(
    rest: VsphereRest,
    cluster_id: str,
    *,
    commit: str,
    hosts: list[str] | None,
    accept_eula: bool,
) -> str | None:
    return lcm.apply_software(
        rest, cluster_id, commit=commit, hosts=hosts, accept_eula=accept_eula
    )


def _get_task(rest: VsphereRest, task_id: str) -> dict[str, Any]:
    return lcm.get_task(rest, task_id)


def wait_task(
    rest: VsphereRest,
    task_id: str,
    *,
    what: str,
    timeout: float = _WAIT_SECONDS,
    poll: float = _POLL_SECONDS,
    clock: Any = time.monotonic,
    sleep: Any = time.sleep,
    nothing: str = "Nothing was committed by that step",
) -> dict[str, Any]:
    """Block until ``task_id`` finishes, or refuse with what is still true.

    A task that is still running when the deadline passes is *not* a failure:
    it may finish a minute later, and saying otherwise invites a duplicate
    commit. The message says exactly that.
    """
    deadline = clock() + timeout
    last_state: str | None = None
    while True:
        try:
            task = _get_task(rest, task_id)
        except RestError as exc:
            raise LcmError(
                f"Could not read the {what} task {sanitize(task_id, 80)}: "
                f"{sanitize(str(exc), 240)}. Its outcome is unknown; check "
                "get_esxi_upgrade_status before retrying."
            ) from exc
        state = lcm.task_status(task)
        if state in _OK:
            return task
        if state in _FAILED:
            raise LcmError(
                f"The {what} task {sanitize(task_id, 80)} finished as {sanitize(state or '', 40)} "
                f"and did not succeed. Its result: {_task_detail(task)}. "
                f"{nothing}; read get_esxi_upgrade_status for the state vCenter "
                "is actually in."
            )
        if state is not None and state not in _RUNNING:
            raise LcmError(
                f"The {what} task {sanitize(task_id, 80)} reported state "
                f"{sanitize(state, 60)}, which this tool does not recognise as "
                "success. Treat it as unfinished: check get_esxi_upgrade_status "
                "in vCenter before retrying."
            )
        last_state = state
        if clock() >= deadline:
            raise LcmError(
                f"The {what} task {sanitize(task_id, 80)} is still "
                f"{sanitize(last_state or 'running', 40)} after {int(timeout)}s. "
                "It was not cancelled and may still succeed; check "
                "get_esxi_upgrade_status before starting another operation on "
                "this cluster."
            )
        sleep(poll)


def _task_detail(task: dict[str, Any]) -> str:
    """A short, sanitized note about a failed task for the error message."""
    result = lcm.task_result(task)
    if result is None:
        return "no result was reported"
    text = str(result)
    return sanitize(text, 240) or "no result was reported"


#: Issue severities that mean "this image cannot be applied as-is".
_SCAN_BLOCKING = {"ERROR", "CRITICAL", "FATAL", "BLOCKER", "FAILED", "FAILURE"}
#: Issue severities that are worth telling the operator but do not block.
_SCAN_ADVISORY = {"WARNING", "WARN", "INFO", "INFORMATION", "NOTE"}


def scan_report(task: dict[str, Any]) -> dict[str, Any]:
    """Interpret a finished scan task's report.

    Returns ``interpretable`` plus the parsed ``warnings`` and ``blocking``
    issues. A report without an ``issues`` list is **not** "no issues": the scan
    may have spoken through a shape this tool does not know, and the write path
    has not been exercised against a live vCenter yet, so an unreadable report
    stops the commit rather than passing as clean.
    """
    result = lcm.task_result(task)
    if isinstance(result, dict):
        raw = result.get("issues")
    elif isinstance(result, list):
        raw = result
    else:
        raw = None
    if not isinstance(raw, list):
        return {"interpretable": False, "issues": [], "warnings": [], "blocking": []}

    issues: list[dict[str, str]] = []
    unparsed = False
    for row in raw:
        if not isinstance(row, dict):
            unparsed = True
            continue
        severity = str(row.get("type") or row.get("severity") or "").strip().upper()
        message = sanitize(
            str(row.get("message") or row.get("description") or "").strip(), 300
        )
        if severity in _SCAN_BLOCKING or severity in _SCAN_ADVISORY:
            issues.append({"severity": severity, "message": message or "(no message)"})
        else:
            unparsed = True
    if unparsed:
        return {"interpretable": False, "issues": issues, "warnings": [], "blocking": []}
    return {
        "interpretable": True,
        "issues": issues,
        "warnings": [i for i in issues if i["severity"] in _SCAN_ADVISORY],
        "blocking": [i for i in issues if i["severity"] in _SCAN_BLOCKING],
    }


def _refuse_for_readiness(readiness: dict[str, Any], tool: str) -> None:
    """Turn blockers and unmeasured fields into one refusal; no REST write behind it."""
    refuse_on(readiness, tool)


def prepare_upgrade(
    si: ServiceInstance,
    rest: VsphereRest,
    *,
    cluster_name: str,
    image_version: str,
) -> dict[str, Any]:
    """Create a draft at ``image_version`` and start validate + scan.

    Returns the draft id and task ids. Refuses before creating anything when the
    readiness measurement has a blocker or an unreadable field.
    """
    readiness = measure_upgrade_readiness(
        cluster_name=cluster_name, image_version=image_version, si=si, rest=rest
    )
    if readiness.get("all_at_target"):
        return {
            "action": "noop",
            "cluster": readiness.get("cluster"),
            "target_image": image_version,
            "hint": "Every host already runs this image; no draft was created.",
        }
    _refuse_for_readiness(readiness, PREPARE_TOOL)

    cluster_id = readiness["cluster_id"]
    draft = _create_draft(rest, cluster_id)
    if not draft:
        raise LcmError(
            "vCenter answered the draft creation without a draft id. Nothing can "
            "be safely edited or deleted afterwards, so the upgrade stops here. "
            "Check vCenter for a stray draft before retrying."
        )
    try:
        _set_base_image(rest, cluster_id, draft, image_version)
        validate_task = _validate_draft(rest, cluster_id, draft)
        scan_task = _scan_draft(rest, cluster_id, draft)
    except RestError as exc:
        residue = _delete_after_failure(rest, cluster_id, draft)
        raise LcmError(
            f"Preparing the draft at {sanitize(image_version, 80)} failed: "
            f"{sanitize(str(exc), 300)}. {residue}"
        ) from exc
    if not validate_task or not scan_task:
        residue = _delete_after_failure(rest, cluster_id, draft)
        raise LcmError(
            "vCenter started a validate or scan step without returning a task id, "
            f"so their outcome cannot be read. {residue}"
        )

    return {
        "action": "prepared",
        "cluster": readiness.get("cluster"),
        "cluster_id": cluster_id,
        "draft": draft,
        "target_image": image_version,
        "validate_task": validate_task,
        "scan_task": scan_task,
        "note": (
            "No desired state changed. The draft is editable and deletable; run "
            "get_esxi_upgrade_status for the scan result, then apply_esxi_upgrade "
            "with confirm to commit and remediate."
        ),
    }


def _delete_after_failure(rest: VsphereRest, cluster_id: str, draft: str) -> str:
    """Best-effort draft cleanup; the returned sentence says what actually happened."""
    try:
        _delete_draft(rest, cluster_id, draft)
    except RestError as exc:
        return (
            f"The draft {sanitize(draft, 80)} could NOT be deleted "
            f"({sanitize(str(exc), 200)}); remove it in vCenter before retrying."
        )
    return f"The draft {sanitize(draft, 80)} was deleted."


def measure_apply_blast_radius(
    si: ServiceInstance,
    rest: VsphereRest,
    *,
    cluster_name: str,
    image_version: str,
    draft_id: str | None = None,
    hosts: list[str] | None = None,
) -> dict[str, Any]:
    """Everything a confirmed apply would touch, plus the draft it would use."""
    readiness = measure_upgrade_readiness(
        cluster_name=cluster_name, image_version=image_version, si=si, rest=rest
    )
    radius: dict[str, Any] = dict(readiness)
    radius["selected_host_ids"] = (
        [sanitize(host, 80) for host in hosts] if hosts is not None else None
    )
    if hosts is not None:
        rows = radius.get("hosts") or []
        if not hosts:
            radius["blockers"].append("hosts was an empty list; omit it for all cluster hosts.")
        elif (radius.get("host_count", len(rows)) is None or not rows
              or any(not row.get("host_id") for row in rows)):
            radius["unmeasured"].append("host_ids")
        elif any(host not in {row["host_id"] for row in rows} for host in hosts):
            radius["blockers"].append(
                "Selected host ids are not members of this cluster; use readiness host_id values."
            )
    radius["irreversible"] = (
        "A failed remediation does not roll back: hosts that finished keep the new "
        "image, hosts that did not stay on the old one, and a host may be left in "
        "maintenance mode. Commit also changes the cluster's desired image even "
        "if apply never runs."
    )
    if readiness.get("all_at_target"):
        radius["blockers"].append(
            "Every host already runs this image. There is nothing to apply, and "
            "committing the same image again would only rewrite the desired state."
        )

    drafts = try_read(
        lambda: _list_drafts(rest, radius["cluster_id"]), "drafts", radius["unmeasured"]
    )
    if drafts is UNREAD or not isinstance(drafts, list):
        return radius
    ids = [d for d in (lcm.draft_id(row) for row in drafts) if d]
    radius["drafts"] = {"count": len(ids), "ids": ids}

    if draft_id is not None:
        chosen = draft_id
        if chosen not in ids:
            radius["blockers"].append(
                f"Draft {sanitize(draft_id, 80)} is not held by this cluster; "
                "run create_esxi_upgrade_draft again and use the draft it returns."
            )
            return radius
    elif len(ids) == 1:
        chosen = ids[0]
    elif not ids:
        radius["blockers"].append(
            "No draft exists for this cluster. Run create_esxi_upgrade_draft first; "
            "apply will not create an unvalidated draft."
        )
        return radius
    else:
        radius["blockers"].append(
            "This cluster holds more than one draft ("
            + ", ".join(sanitize(d, 40) for d in ids[:6])
            + "). Delete the stale ones or pass the draft id explicitly; guessing "
            "which one to commit could commit the wrong image."
        )
        return radius

    radius["draft"] = chosen
    draft = try_read(
        lambda: _get_draft(rest, radius["cluster_id"], chosen),
        "draft_image",
        radius["unmeasured"],
    )
    if draft is UNREAD or not isinstance(draft, dict):
        return radius
    software = draft.get("software")
    found = lcm.base_image_version(software if isinstance(software, dict) else draft)
    radius["draft_image"] = found
    if found is None:
        radius["unmeasured"].append("draft_image")
    elif found != image_version:
        radius["blockers"].append(
            f"Draft {sanitize(chosen, 80)} targets {sanitize(found, 80)}, not the "
            f"requested {sanitize(image_version, 80)}. Prepare a draft for the "
            "requested image and retry."
        )
    return radius


def apply_upgrade(
    si: ServiceInstance,
    rest: VsphereRest,
    *,
    cluster_name: str,
    image_version: str,
    confirm: bool = False,
    accept_eula: bool = False,
    draft_id: str | None = None,
    hosts: list[str] | None = None,
    wait_seconds: float = _WAIT_SECONDS,
) -> dict[str, Any]:
    """Preview or execute commit + apply for an already prepared draft."""
    radius = measure_apply_blast_radius(
        si, rest, cluster_name=cluster_name, image_version=image_version,
        draft_id=draft_id, hosts=hosts
    )
    if not confirm:
        return preview(radius)

    if not accept_eula:
        raise GateRefusedError(
            f"{APPLY_TOOL} refused: accept_eula is false. vLCM remediation cannot "
            "start without an explicit EULA acceptance by the caller; this tool "
            "will not accept it on anyone's behalf. Re-run with accept_eula=True "
            "only after the user has agreed to VMware's EULA."
        )
    _refuse_for_readiness(radius, APPLY_TOOL)

    cluster_id = radius["cluster_id"]
    draft = radius["draft"]

    scan_task = _scan_draft(rest, cluster_id, draft)
    if not scan_task:
        raise LcmError(
            "vCenter did not return a scan task id for this draft, so the scan "
            "gate cannot be read. Nothing was committed; inspect the draft in "
            "vCenter before retrying."
        )
    scan_result = wait_task(rest, scan_task, what="scan", timeout=wait_seconds)
    report = scan_report(scan_result)
    if not report["interpretable"]:
        raise LcmError(
            "The scan finished but this tool cannot interpret its report (no "
            "readable issue list), so it cannot tell whether the image is "
            "compatible. Nothing was committed. Inspect the draft's scan result "
            "in vCenter; if it is clean, commit and apply from vSphere Client, "
            "and report the report's shape so this gate can learn it."
        )
    if report["blocking"]:
        details = "; ".join(
            f"{issue['severity']}: {issue['message']}" for issue in report["blocking"][:5]
        )
        raise LcmError(
            f"The scan reported {len(report['blocking'])} blocking issue(s): "
            f"{details}. Nothing was committed. Resolve them (add-on, component or "
            "hardware compatibility), then run create_esxi_upgrade_draft again."
        )

    commit_task = _commit_draft(rest, cluster_id, draft)
    if not commit_task:
        raise LcmError(
            "vCenter did not return a commit task id. The draft was not "
            "necessarily committed; check get_esxi_upgrade_status before retrying."
        )
    commit_result = wait_task(rest, commit_task, what="commit", timeout=wait_seconds)
    commit = _commit_id(commit_result)
    if commit is None:
        raise LcmError(
            f"The commit task {sanitize(commit_task, 80)} succeeded but returned no "
            "readable commit id. The cluster's DESIRED image may already be the "
            "target image even though no host was remediated; read "
            "get_esxi_upgrade_status before doing anything else, and use vCenter "
            "to apply or revert that commit."
        )

    try:
        apply_task = _apply_software(
            rest, cluster_id, commit=commit, hosts=hosts, accept_eula=True
        )
    except RestError as exc:
        raise LcmError(
            f"Commit {sanitize(commit, 80)} (task {sanitize(commit_task, 80)}) "
            "has changed the cluster's desired image, but the remediation request "
            "did not return a readable outcome. Remediation is unknown and may "
            "already be running. Do not retry automatically; inspect "
            "get_esxi_upgrade_status and vSphere Client first."
        ) from exc
    if not apply_task:
        raise LcmError(
            f"Commit {sanitize(commit, 80)} is now the cluster's desired image, but "
            "vCenter returned no apply task id. Remediation may not have started: "
            "read get_esxi_upgrade_status and apply the commit from vCenter if "
            "necessary."
        )

    return {
        "action": "apply_started",
        "cluster": radius.get("cluster"),
        "cluster_id": cluster_id,
        "target_image": image_version,
        "draft": draft,
        "commit": commit,
        "commit_task": commit_task,
        "apply_task": apply_task,
        "scan_warnings": report["warnings"],
        "note": (
            "Remediation is asynchronous and was not waited on. Poll "
            "get_esxi_upgrade_status, then read the per-host last-apply result: a "
            "task that ends as success does not by itself mean every host "
            "upgraded."
        ),
    }


def _commit_id(task: dict[str, Any]) -> str | None:
    """The commit id from a finished commit task; ``None`` when it is not readable."""
    result = lcm.task_result(task)
    if isinstance(result, str):
        return result.strip() or None
    if isinstance(result, dict):
        for key in ("commit", "commit_id", "id"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None
