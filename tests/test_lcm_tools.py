"""The vLCM tools as an agent sees them: names, read-only hints, payloads, errors."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from vmware_aiops.config import AppConfig, TargetConfig
from vmware_aiops.mcp_server import _shared
from vmware_aiops.mcp_server import server as _server  # noqa: F401 — registers the tools
from vmware_aiops.mcp_server.tools import lcm as lcm_tools
from vmware_aiops.ops.lcm_common import LcmError

VC = TargetConfig(name="home-vcenter", host="192.0.2.16", config_username="admin")

READ_TOOLS = (
    "list_lcm_base_images",
    "get_esxi_upgrade_readiness",
    "get_esxi_upgrade_status",
)

WRITE_TOOLS = (
    "create_esxi_upgrade_draft",
    "push_esxi_upgrade_image",
    "enable_lcm_image_mode",
    "apply_esxi_upgrade",
)


@pytest.fixture(autouse=True)
def config(monkeypatch):
    cfg = AppConfig(targets=(VC,))

    class _Mgr:
        _config = cfg

    monkeypatch.setattr(_shared, "_ensure_conn_mgr", lambda: _Mgr())
    return cfg


def _tools() -> dict:
    return {tool.name: tool for tool in asyncio.run(_shared.mcp.list_tools())}


def test_the_read_tools_are_registered_and_declared_read_only():
    tools = _tools()

    for name in READ_TOOLS:
        assert name in tools, f"{name} is not registered"
        assert tools[name].annotations.readOnlyHint is True


def test_readiness_and_status_need_a_cluster_and_nothing_else():
    tools = _tools()

    for name in ("get_esxi_upgrade_readiness", "get_esxi_upgrade_status"):
        required = tools[name].inputSchema.get("required", [])
        assert required == ["cluster"], f"{name} requires {required}"


def test_base_image_listing_reports_the_version_and_names_the_target(monkeypatch):
    rest = SimpleNamespace(
        product_version=lambda: "8.0.3.0",
    )
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: rest)
    monkeypatch.setattr(
        "vmware_aiops.rest.lcm.list_base_images",
        lambda _rest: [
            {"version": "8.0.3-24022510", "display_name": "ESXi 8.0.3"},
            {"version": "9.0.2-24500000", "display_name": "ESXi 9.0.2"},
        ],
    )

    out = lcm_tools.list_lcm_base_images()

    assert out["count"] == 2
    assert out["vcenter_version"] == "8.0.3.0"
    assert [image["version"] for image in out["base_images"]] == [
        "8.0.3-24022510",
        "9.0.2-24500000",
    ]
    assert out["target"] == {"name": "home-vcenter", "type": "vcenter"}


def test_an_unreadable_image_row_is_not_invented():
    out = lcm_tools._image_summary({"display_name": "ESXi ?"})

    assert out["version"] is None
    assert out["display_name"] == "ESXi ?"


def test_readiness_delegates_and_the_target_is_stamped(monkeypatch):
    monkeypatch.setattr(lcm_tools, "_get_connection", lambda _target=None: object())
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: object())
    monkeypatch.setattr(
        "vmware_aiops.ops.lcm_readiness.measure_upgrade_readiness",
        lambda **kwargs: {"cluster": kwargs["cluster_name"], "blockers": []},
    )

    out = lcm_tools.get_esxi_upgrade_readiness(cluster="cls01")

    assert out["cluster"] == "cls01"
    assert out["target"] == {"name": "home-vcenter", "type": "vcenter"}


def test_the_write_tools_are_registered_with_their_real_hints():
    tools = _tools()

    for name in WRITE_TOOLS:
        assert name in tools, f"{name} is not registered"
        assert tools[name].annotations.readOnlyHint is False

    assert tools["create_esxi_upgrade_draft"].annotations.destructiveHint is False
    assert tools["push_esxi_upgrade_image"].annotations.destructiveHint is False
    assert tools["enable_lcm_image_mode"].annotations.destructiveHint is True
    assert tools["apply_esxi_upgrade"].annotations.destructiveHint is True


def test_both_new_gates_default_to_a_preview():
    tools = _tools()

    for name in ("enable_lcm_image_mode", "push_esxi_upgrade_image"):
        properties = tools[name].inputSchema["properties"]
        assert properties["confirm"]["default"] is False, f"{name} acts by default"


def test_enable_lcm_image_mode_previews_its_blast_radius_before_any_write(monkeypatch):
    """The destructive conversion tool must answer a bare call with a preview."""
    seen: dict = {}

    def measure(_si, _rest, **kwargs):
        seen.update(kwargs)
        return {
            "cluster": "cls01",
            "cluster_id": "domain-c49",
            "image_mode": False,
            "blockers": [],
            "unmeasured": [],
            "irreversible": "image mode cannot be undone here",
        }

    monkeypatch.setattr(lcm_tools, "_get_connection", lambda _target=None: object())
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_convert.measure_conversion", measure)

    out = lcm_tools.enable_lcm_image_mode(cluster="cls01")

    assert seen["cluster_name"] == "cls01"
    assert out["action"] == "preview"
    assert "blast_radius" in out


def test_push_does_not_flip_the_gate_default_and_passes_it_through(monkeypatch):
    seen: dict = {}

    def push(_si, _rest, **kwargs):
        seen.update(kwargs)
        return {"action": "preview", "blast_radius": {}}

    monkeypatch.setattr(lcm_tools, "_get_connection", lambda _target=None: object())
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_stage.push_upgrade_image", push)

    lcm_tools.push_esxi_upgrade_image(cluster="cls01", image_version="8.0.3-0.35.24280767")

    assert seen["confirm"] is False


def test_enable_lcm_image_mode_passes_confirm_through(monkeypatch):
    seen: dict = {}

    def enable(_si, _rest, **kwargs):
        seen.update(kwargs)
        return {"action": "image_mode_enabled"}

    monkeypatch.setattr(lcm_tools, "_get_connection", lambda _target=None: object())
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_convert.enable_image_mode", enable)

    out = lcm_tools.enable_lcm_image_mode(cluster="cls01", confirm=True)

    assert seen == {"cluster_name": "cls01", "confirm": True}
    assert out["action"] == "image_mode_enabled"


def test_push_passes_confirm_and_hosts_through(monkeypatch):
    seen: dict = {}

    def push(_si, _rest, **kwargs):
        seen.update(kwargs)
        return {"action": "stage_started", "stage_task": "s-1"}

    monkeypatch.setattr(lcm_tools, "_get_connection", lambda _target=None: object())
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_stage.push_upgrade_image", push)

    lcm_tools.push_esxi_upgrade_image(
        cluster="cls01",
        image_version="8.0.3-0.35.24280767",
        confirm=True,
        hosts=["host-101"],
    )

    assert seen == {
        "cluster_name": "cls01",
        "image_version": "8.0.3-0.35.24280767",
        "confirm": True,
        "hosts": ["host-101"],
    }


def test_apply_requires_the_cluster_and_image_and_never_silently_confirms():
    tool = _tools()["apply_esxi_upgrade"]
    required = tool.inputSchema.get("required", [])
    properties = tool.inputSchema["properties"]

    assert required == ["cluster", "image_version"]
    assert properties["confirm"]["default"] is False
    assert properties["accept_eula"]["default"] is False


def test_prepare_delegates_with_the_callers_names(monkeypatch):
    seen: dict = {}

    def prepare(_si, _rest, **kwargs):
        seen.update(kwargs)
        return {"action": "prepared", "draft": "d-1"}

    monkeypatch.setattr(lcm_tools, "_get_connection", lambda _target=None: object())
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_mgmt.prepare_upgrade", prepare)

    out = lcm_tools.create_esxi_upgrade_draft(cluster="cls01", image_version="8.0.3-0.35.24280767")

    assert seen == {"cluster_name": "cls01", "image_version": "8.0.3-0.35.24280767"}
    assert out["draft"] == "d-1"


def test_apply_does_not_flip_the_gate_default_and_passes_it_through(monkeypatch):
    seen: dict = {}

    def apply(_si, _rest, **kwargs):
        seen.update(kwargs)
        return {"action": "preview", "blast_radius": {}}

    monkeypatch.setattr(lcm_tools, "_get_connection", lambda _target=None: object())
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_mgmt.apply_upgrade", apply)

    lcm_tools.apply_esxi_upgrade(cluster="cls01", image_version="8.0.3-0.35.24280767")

    assert seen["confirm"] is False
    assert seen["accept_eula"] is False


def test_a_missing_cluster_keeps_its_teaching_message(monkeypatch):
    """LcmError must reach the agent as text, not as "LcmError: operation failed"."""
    message = "Cluster 'nope' not found. Run 'vmware-aiops summary' (MCP: cluster_health_summary)."

    def boom(**_kwargs):
        raise LcmError(message)

    monkeypatch.setattr(lcm_tools, "_get_connection", lambda _target=None: object())
    monkeypatch.setattr(lcm_tools, "rest_for_name", lambda _target=None: object())
    monkeypatch.setattr("vmware_aiops.ops.lcm_readiness.measure_upgrade_readiness", boom)

    out = lcm_tools.get_esxi_upgrade_readiness(cluster="nope")

    assert out["error"] == message
    assert "vmware-aiops summary" in out["error"]
    assert out["hint"]
