"""Malformed first-run configuration must name its repair on both user surfaces."""
from __future__ import annotations

import asyncio

import mcp.types as mcp_types
import pytest
from vmware_policy.budget import reset_budget
from vmware_policy.policy import reset_policy_engine
from vmware_policy.undo import reset_undo_store

from vmware_aiops.config import load_config
from vmware_aiops.mcp_server import _shared
from vmware_aiops.mcp_server.server import mcp

SENTINEL = "private-config-value-sentinel"
MALFORMED = [
    (f"targets: null\nfuture_key: {SENTINEL}\n", ("targets", "iterable")),
    (f"targets: 123\nfuture_key: {SENTINEL}\n", ("targets", "iterable")),
    (f"targets: []\nscanner:\n  log_types: null\n  future_key: {SENTINEL}\n",
     ("scanner.log_types", "iterable")),
    (f"targets: []\nscanner:\n  log_types: 123\n  future_key: {SENTINEL}\n",
     ("scanner.log_types", "iterable")),
    (f"- {SENTINEL}\n", ("configuration", "mapping")),
    (f"targets:\n  - name: {SENTINEL}\n", ("targets[0]", "host")),
    (f"targets: []\nscanner: [{SENTINEL}]\n", ("scanner", "mapping")),
    (f"targets: []\nnotify: [{SENTINEL}]\n", ("notify", "mapping")),
    (f"targets:\n  - host: {SENTINEL}\n", ("targets[0]", "name")),
    (f"targets: [{SENTINEL}]\n", ("targets[0]", "mapping")),
]


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_HOME", str(tmp_path / "ops"))
    monkeypatch.setattr(_shared, "_conn_mgr", None)
    connections = []

    def unexpected_connect(*args, **kwargs):
        connections.append(True)
        raise AssertionError("Invalid configuration must fail before connecting")

    monkeypatch.setattr("pyVim.connect.SmartConnect", unexpected_connect)
    reset_budget()
    reset_policy_engine()
    reset_undo_store()
    yield
    reset_budget()
    reset_policy_engine()
    reset_undo_store()
    assert connections == []


def configured_path(tmp_path, monkeypatch, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("VMWARE_AIOPS_CONFIG", str(path))
    return path


@pytest.mark.parametrize(("yaml_text", "required"), MALFORMED)
def test_malformed_config_has_an_actionable_error_frame(tmp_path, monkeypatch, yaml_text, required):
    configured_path(tmp_path, monkeypatch, yaml_text)
    handler = mcp._mcp_server.request_handlers[mcp_types.CallToolRequest]
    request = mcp_types.CallToolRequest(
        method="tools/call",
        params=mcp_types.CallToolRequestParams(
            name="list_drs_rules", arguments={"cluster": "test-cluster", "target": "lab"}
        ),
    )
    result = asyncio.run(handler(request)).root
    assert result.isError is True
    text = "\n".join(x.text for x in result.content if isinstance(x, mcp_types.TextContent))
    for fragment in (*required, "vmware-aiops init", "config.example.yaml"):
        assert fragment in text
    assert SENTINEL not in text


@pytest.mark.parametrize(("yaml_text", "required"), MALFORMED)
def test_malformed_config_has_an_actionable_cli_error(tmp_path, monkeypatch, yaml_text, required):
    from typer.testing import CliRunner

    from vmware_aiops.cli import app

    configured_path(tmp_path, monkeypatch, yaml_text)
    result = CliRunner().invoke(app, ["cluster", "drs-rules", "test-cluster", "--target", "lab"])
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    text = " ".join(result.output.split())  # Rich wraps at the terminal's width.
    for fragment in (*required, "vmware-aiops init", "config.example.yaml"):
        assert fragment in text
    assert SENTINEL not in text


@pytest.mark.parametrize("document", ["", "null", "false", "0", "[]", "{}"])
def test_falsey_document_fallback_is_unchanged(tmp_path, monkeypatch, document):
    path = configured_path(tmp_path, monkeypatch, document)
    assert load_config(path).targets == ()


@pytest.mark.parametrize("document", ["targets: {}", 'targets: ""'])
def test_previously_accepted_empty_target_iterables_are_unchanged(tmp_path, monkeypatch, document):
    path = configured_path(tmp_path, monkeypatch, document)
    assert load_config(path).targets == ()


def test_valid_fields_environment_and_unknown_keys_are_unchanged(tmp_path, monkeypatch):
    from vmware_aiops.policy_environment import _environment_for

    path = configured_path(tmp_path, monkeypatch, """
targets:
  - name: lab
    host: lab.example.invalid
    username: configured-user
    environment: acceptance-read
    future_key: ignored
scanner:
  interval_minutes: 5
  future_key: ignored
notify:
  webhook_timeout: 7
  future_key: ignored
future_section: ignored
""")
    monkeypatch.setenv("VMWARE_LAB_USERNAME", "environment-user")
    cfg = load_config(path)
    assert cfg.get_target("lab").username == "environment-user"
    assert cfg.environment_for("lab") == "acceptance-read"
    assert _environment_for("lab") == "acceptance-read"
    assert cfg.scanner.interval_minutes == 5
    assert cfg.notify.webhook_timeout == 7


@pytest.mark.parametrize("value,expected", [
    ("[]", ()), ("{}", ()), ('""', ()),
    ('"ab"', ("a", "b")), ('[vpxd, hostd]', ("vpxd", "hostd")),
    ('{vpxd: ignored}', ("vpxd",)),
])
def test_previously_accepted_scanner_iterables_are_unchanged(
    tmp_path, monkeypatch, value, expected
):
    path = configured_path(tmp_path, monkeypatch, f"targets: []\nscanner:\n  log_types: {value}\n")
    assert load_config(path).scanner.log_types == expected
