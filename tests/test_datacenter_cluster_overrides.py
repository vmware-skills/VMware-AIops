"""The CLI and MCP tools must let a caller select a datacenter and cluster.

The ops layer resolves a datacenter by searching for ``vim.Datacenter`` and
accepts ``datacenter_name``/``cluster``, but no caller could pass them: on a
multi-DC vCenter every create/deploy silently used the first datacenter. These
tests pin the forwarding from both entry points.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from typer.testing import CliRunner
from vmware_policy.budget import reset_budget
from vmware_policy.policy import reset_policy_engine
from vmware_policy.undo import reset_undo_store

import vmware_aiops.mcp_server.tools.deploy as deploy_tools
import vmware_aiops.mcp_server.tools.vm as vm_tools
from vmware_aiops.cli import app
from vmware_aiops.ops import vm_deploy, vm_lifecycle


@pytest.fixture(autouse=True)
def _reset_state():
    reset_policy_engine()
    reset_budget()
    reset_undo_store()
    yield
    reset_policy_engine()
    reset_budget()
    reset_undo_store()


@pytest.mark.unit
def test_mcp_create_vm_forwards_datacenter_and_cluster(monkeypatch):
    calls: dict = {}

    def fake_create(si, **kwargs):
        calls.update(kwargs)
        return "created"

    monkeypatch.setattr(vm_tools, "_get_connection", lambda target=None: MagicMock())
    monkeypatch.setattr(vm_tools, "_ops_create_vm", fake_create)

    assert vm_tools.create_vm("vm1", datacenter="dc1", cluster="cl1") == "created"
    assert calls["datacenter_name"] == "dc1"
    assert calls["cluster"] == "cl1"


@pytest.mark.unit
def test_mcp_ova_deploy_forwards_datacenter_and_cluster(monkeypatch):
    calls: dict = {}

    def fake_deploy(si, **kwargs):
        calls.update(kwargs)
        return "deployed"

    monkeypatch.setattr(deploy_tools, "_get_connection", lambda target=None: MagicMock())
    monkeypatch.setattr(vm_deploy, "deploy_ova", fake_deploy)

    result = deploy_tools.deploy_vm_from_ova(
        "/tmp/x.ova", "vm1", "ds1", datacenter="dc1", cluster="cl1", target="t"
    )
    assert result == "deployed"
    assert calls["datacenter_name"] == "dc1"
    assert calls["cluster"] == "cl1"


@pytest.mark.unit
def test_cli_vm_create_passes_datacenter_and_cluster(monkeypatch):
    calls: dict = {}

    def fake_create(si, **kwargs):
        calls.update(kwargs)
        return "created"

    monkeypatch.setattr(
        "vmware_aiops.cli.vm._get_connection",
        lambda *a, **k: (MagicMock(), None),
    )
    monkeypatch.setattr(vm_lifecycle, "create_vm", fake_create)

    result = CliRunner().invoke(
        app,
        ["vm", "create", "vm1", "--datacenter", "dc1", "--cluster", "cl1", "--target", "t"],
    )
    assert result.exit_code == 0, result.output
    assert calls["datacenter_name"] == "dc1"
    assert calls["cluster"] == "cl1"


@pytest.mark.unit
def test_cli_deploy_ova_passes_datacenter_and_cluster(monkeypatch):
    calls: dict = {}

    def fake_deploy(si, **kwargs):
        calls.update(kwargs)
        return "deployed"

    monkeypatch.setattr(
        "vmware_aiops.cli.deploy._get_connection",
        lambda *a, **k: (MagicMock(), None),
    )
    monkeypatch.setattr("vmware_aiops.cli.deploy._double_confirm", lambda *a, **k: None)
    monkeypatch.setattr(vm_deploy, "deploy_ova", fake_deploy)

    result = CliRunner().invoke(
        app,
        ["deploy", "ova", "/tmp/x.ova", "--name", "vm1", "--datastore", "ds1",
         "--datacenter", "dc1", "--cluster", "cl1", "--target", "t"],
    )
    assert result.exit_code == 0, result.output
    assert calls["datacenter_name"] == "dc1"
    assert calls["cluster"] == "cl1"
