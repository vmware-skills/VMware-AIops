"""Typed reads over the ESX Settings REST surface (paths only, no policy).

One module owns the endpoint templates so an 8.0/9.x path change is a single
diff, and so ops code never builds URLs by string concatenation. IDs are vCenter
morefs (``domain-c8``, ``host-101``), not display names.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from vmware_aiops.rest.client import RestPayloadError, VsphereRest


def _id(value: str) -> str:
    return quote(value, safe="")


def _rows(data: Any, what: str, path: str) -> list[Any]:
    """A list payload as the API documents it: a bare list or ``{"items": [...]}``.

    Anything else raises: ``[]`` would claim the depot/cluster holds nothing,
    which is not what an unreadable answer says (形态 #1).
    """
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return data["items"]
    raise RestPayloadError(
        f"vCenter answered {path} with a payload this tool cannot read for {what} "
        f"(got {type(data).__name__}; expected a list or {{'items': [...]}}). "
        "Treat it as unreadable, not as empty: check the vCenter version and "
        "report the payload's shape."
    )


def cluster_base(cluster_id: str) -> str:
    return f"/api/esx/settings/clusters/{_id(cluster_id)}"


def get_enablement(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    """Whether the cluster is managed by a single software specification."""
    data = rest.get_json(f"{cluster_base(cluster_id)}/enablement/software")
    return data if isinstance(data, dict) else {}


def list_base_images(rest: VsphereRest) -> list[dict[str, Any]]:
    """Base images currently in the synced/imported depots."""
    path = "/api/esx/settings/depot-content/base-images"
    return [x for x in _rows(rest.get_json(path), "base images", path) if isinstance(x, dict)]


def get_software(rest: VsphereRest, cluster_id: str) -> dict[str, Any]:
    """The cluster's current desired software specification."""
    data = rest.get_json(f"{cluster_base(cluster_id)}/software")
    return data if isinstance(data, dict) else {}


def list_drafts(rest: VsphereRest, cluster_id: str) -> list[Any]:
    """Draft ids currently held for the cluster (uncommitted specifications)."""
    path = f"{cluster_base(cluster_id)}/software/drafts"
    data = rest.get_json(path)
    if isinstance(data, dict) and "items" not in data:
        if all(isinstance(key, str) and key.strip() and isinstance(value, dict)
               for key, value in data.items()):
            return list(data)
        raise RestPayloadError(
            "vCenter returned an unreadable draft map; inspect drafts in vSphere Client."
        )
    return _rows(data, "drafts", path)


def draft_id(row: Any) -> str | None:
    """The id from a draft row; the payload has been seen as a bare string too."""
    if isinstance(row, str):
        return row.strip() or None
    if isinstance(row, dict):
        for key in ("draft", "id"):
            value = row.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def get_compliance(rest: VsphereRest, cluster_id: str) -> Any:
    return rest.get_json(f"{cluster_base(cluster_id)}/software/compliance")


def get_last_apply_result(rest: VsphereRest, cluster_id: str) -> Any:
    return rest.get_json(f"{cluster_base(cluster_id)}/software/reports/last-apply-result")


def get_task(rest: VsphereRest, task_id: str) -> dict[str, Any]:
    data = rest.get_json(f"/api/cis/tasks/{_id(task_id)}")
    return data if isinstance(data, dict) else {}


def task_status(task: dict[str, Any]) -> str | None:
    """The upper-cased state from a CIS task body, or None when it is absent."""
    for key in ("status", "state"):
        value = task.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().upper()
    return None


def task_result(task: dict[str, Any]) -> Any:
    """The task's result payload; both ``result`` and ``data`` are documented shapes."""
    for key in ("result", "data"):
        if key in task:
            return task[key]
    return None


# -- drafts (the write side; nothing here changes desired state) -------------


def create_draft(rest: VsphereRest, cluster_id: str) -> str | None:
    """Create a draft based on the current desired software; returns its id."""
    data = rest.post_json(f"{cluster_base(cluster_id)}/software/drafts")
    return draft_id(data) or _task_id(data)


def get_draft(rest: VsphereRest, cluster_id: str, draft: str) -> dict[str, Any]:
    data = rest.get_json(f"{cluster_base(cluster_id)}/software/drafts/{_id(draft)}")
    return data if isinstance(data, dict) else {}


def set_base_image(
    rest: VsphereRest, cluster_id: str, draft: str, version: str
) -> None:
    """Point a draft at ``version``. Add-ons/components are left as the draft copied them."""
    rest.put_json(
        f"{cluster_base(cluster_id)}/software/drafts/{_id(draft)}/software/base-image",
        body={"version": version},
    )


def _draft_action(
    rest: VsphereRest, cluster_id: str, draft: str, action: str
) -> str | None:
    data = rest.post_json(
        f"{cluster_base(cluster_id)}/software/drafts/{_id(draft)}",
        params={"action": action, "vmw-task": "true"},
    )
    return _task_id(data)


def validate_draft(rest: VsphereRest, cluster_id: str, draft: str) -> str | None:
    return _draft_action(rest, cluster_id, draft, "validate")


def scan_draft(rest: VsphereRest, cluster_id: str, draft: str) -> str | None:
    return _draft_action(rest, cluster_id, draft, "scan")


def commit_draft(rest: VsphereRest, cluster_id: str, draft: str) -> str | None:
    """Start the commit task. From its success on, the cluster's desired image is the draft's."""
    return _draft_action(rest, cluster_id, draft, "commit")


def delete_draft(rest: VsphereRest, cluster_id: str, draft: str) -> None:
    """Remove an uncommitted draft. Safe to call when it already vanished (404)."""
    rest.delete_json(f"{cluster_base(cluster_id)}/software/drafts/{_id(draft)}")


def apply_software(
    rest: VsphereRest,
    cluster_id: str,
    *,
    commit: str,
    hosts: list[str] | None,
    accept_eula: bool,
) -> str | None:
    """Start remediation of ``hosts`` (or the whole cluster) at ``commit``."""
    body: dict[str, Any] = {"commit": commit, "accept_eula": accept_eula}
    if hosts is not None:
        body["hosts"] = list(hosts)
    data = rest.post_json(
        f"{cluster_base(cluster_id)}/software",
        params={"action": "apply", "vmw-task": "true"},
        body=body,
    )
    return _task_id(data)


def stage_software(
    rest: VsphereRest,
    cluster_id: str,
    *,
    hosts: list[str] | None,
    commit: str | None = None,
) -> str | None:
    """Download the desired image payload onto ``hosts`` without remediating them.

    ``commit`` is optional: the API uses the latest committed software when it
    is omitted, which is the cluster's current desired image.
    """
    body: dict[str, Any] = {}
    if commit:
        body["commit"] = commit
    if hosts is not None:
        body["hosts"] = list(hosts)
    data = rest.post_json(
        f"{cluster_base(cluster_id)}/software",
        params={"action": "stage", "vmw-task": "true"},
        body=body,
    )
    return _task_id(data)


# -- image-mode conversion (baseline -> single image) -----------------------


def check_enablement(rest: VsphereRest, cluster_id: str) -> str | None:
    """Start the cluster's own prerequisite check for enabling image mode.

    The documented ``CheckSpec`` marks ``checks_to_skip`` required; an empty
    list means "run every check". The task body is documented to carry no
    result, so the report is read separately (``get_last_check_result``).
    """
    data = rest.post_json(
        f"{cluster_base(cluster_id)}/enablement/software",
        params={"action": "check", "vmw-task": "true"},
        body={"checks_to_skip": []},
    )
    return _task_id(data)


def get_last_check_result(rest: VsphereRest, cluster_id: str) -> Any:
    """vCenter's own report from the most recent enablement check."""
    return rest.get_json(
        f"{cluster_base(cluster_id)}/software/reports/last-check-result"
    )


def enable_software(
    rest: VsphereRest, cluster_id: str, *, skip_software_check: bool = False
) -> str | None:
    """Enable single-image management. The mode change itself is not reversible here."""
    data = rest.put_json(
        f"{cluster_base(cluster_id)}/enablement/software",
        params={"vmw-task": "true"},
        body={"skip_software_check": skip_software_check},
    )
    return _task_id(data)


def _task_id(data: Any) -> str | None:
    """A CIS task id from a bare string or a wrapped body."""
    if isinstance(data, str):
        return data.strip() or None
    if isinstance(data, dict):
        for key in ("task", "task_id", "id"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def list_depots(rest: VsphereRest) -> list[dict[str, Any]]:
    path = "/api/esx/settings/depots"
    return [x for x in _rows(rest.get_json(path), "depots", path) if isinstance(x, dict)]


def base_image_version(software: dict[str, Any]) -> str | None:
    """The desired base-image version from a software spec, or None if unreadable.

    The vSphere API has used ``base_image`` (9.x) and ``baseImage`` in examples;
    accepting both is defensive, not a licence to guess arbitrary keys.
    """
    for key in ("base_image", "baseImage", "base-image"):
        value = software.get(key)
        if isinstance(value, dict):
            version = value.get("version")
            if isinstance(version, str) and version.strip():
                return version.strip()
    version = software.get("version")
    if isinstance(version, str) and version.strip():
        return version.strip()
    return None


def enabled(enablement: dict[str, Any]) -> bool | None:
    for key in ("enabled", "is_enabled", "software_enabled"):
        value = enablement.get(key)
        if isinstance(value, bool):
            return value
    return None
