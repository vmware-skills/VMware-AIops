"""Deployment checks import no consumer config or shared dotenv."""

import importlib
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

PACKAGE = "vmware_aiops"
SKILL = "aiops"


def test_import_is_pure_with_private_home(tmp_path):
    home = tmp_path / "home"
    directory = home / ("." + PACKAGE.replace("_", "-"))
    directory.mkdir(parents=True)
    dotenv = directory / ".env"
    dotenv.write_text("VMWARE_FIXTURE_PASSWORD=SYNTHETIC_DO_NOT_USE\n", encoding="utf-8")
    before = dotenv.read_bytes()
    env = {k: v for k, v in os.environ.items() if not k.startswith(("VMWARE_", "OPS_"))}
    env.update(HOME=str(home), USERPROFILE=str(home), OPS_HOME=str(home / "ops"))
    result = subprocess.run(
        [sys.executable, "-c", f"import {PACKAGE}.deployment"], env=env, capture_output=True
    )
    assert result.returncode == 0
    assert dotenv.read_bytes() == before
    assert not (home / "ops").exists()
    assert result.stdout == b"" and result.stderr == b""


def test_delegates_only_to_policy_local_entry(monkeypatch):
    module = ModuleType("vmware_policy.preflight")
    calls = []

    def check(argv, *, skill):
        calls.append((argv, skill))
        return 1

    module.main = check
    monkeypatch.setitem(sys.modules, "vmware_policy.preflight", module)
    entry = importlib.import_module(PACKAGE + ".deployment")
    assert entry.main(["--manifest", "private.json", "--format", "json"]) == 1
    assert calls == [(["--manifest", "private.json", "--format", "json"], SKILL)]


def test_missing_policy_api_is_a_friendly_error(monkeypatch, capsys):
    monkeypatch.setitem(
        sys.modules, "vmware_policy.preflight", ModuleType("vmware_policy.preflight")
    )
    entry = importlib.import_module(PACKAGE + ".deployment")
    assert entry.main(["--manifest", "PRIVATE-SENTINEL.json"]) == 2
    result = capsys.readouterr()
    assert result.out == ""
    assert "paired" in result.err and "Traceback" not in result.err
    assert "PRIVATE-SENTINEL" not in result.err


def test_packaged_console_mapping():
    import tomllib

    root = Path(__file__).resolve().parents[1]
    mapping = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["scripts"]
    assert mapping[PACKAGE.replace("_", "-") + "-deployment-check"] == PACKAGE + ".deployment:main"


def test_service_export_flag_is_explicit_in_help():
    from typer.testing import CliRunner

    app = importlib.import_module(PACKAGE + ".cli").app
    result = CliRunner().invoke(app, ["mcp", "--help"])
    assert result.exit_code == 0 and "--deployment-evidence" in result.stdout


def test_service_export_flag_is_forwarded_only_when_selected(monkeypatch):
    from typer.testing import CliRunner

    fake = ModuleType(PACKAGE + ".mcp_server.server")
    calls = []
    fake.main = lambda **kwargs: calls.append(kwargs)
    monkeypatch.setitem(sys.modules, PACKAGE + ".mcp_server.server", fake)
    app = importlib.import_module(PACKAGE + ".cli").app
    plain = CliRunner().invoke(app, ["mcp"])
    assert plain.exit_code == 0
    assert "deployment_evidence" not in calls[-1]
    selected = CliRunner().invoke(app, ["mcp", "--deployment-evidence", "new-report.json"])
    assert selected.exit_code == 0
    assert calls[-1]["deployment_evidence"] == "new-report.json"


def test_policy_failure_does_not_expose_private_error(monkeypatch, capsys):
    module = ModuleType("vmware_policy.preflight")

    def fail(*args, **kwargs):
        raise RuntimeError("SECRET-EXCEPTION-SENTINEL")

    module.main = fail
    monkeypatch.setitem(sys.modules, "vmware_policy.preflight", module)
    entry = importlib.import_module(PACKAGE + ".deployment")
    assert entry.main([]) == 2
    output = capsys.readouterr()
    assert "SECRET-EXCEPTION" not in output.err and "Traceback" not in output.err


def test_unsupported_result_is_not_success(monkeypatch):
    module = ModuleType("vmware_policy.preflight")
    module.main = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, "vmware_policy.preflight", module)
    assert importlib.import_module(PACKAGE + ".deployment").main([]) == 2


def test_server_refuses_export_with_older_policy_api(monkeypatch, capsys):
    from vmware_policy import serve

    server = importlib.import_module(PACKAGE + ".mcp_server.server")
    monkeypatch.setattr(server, "_exit_on_stop_signals", lambda: None)
    calls = []

    def older(app, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(serve, "run_server", older)
    import pytest

    with pytest.raises(SystemExit) as exc:
        server.main(deployment_evidence="PRIVATE-PATH-SENTINEL.json")
    assert exc.value.code == 2 and not calls
    text = capsys.readouterr().err
    assert "paired Policy" in text and "SENTINEL" not in text and "Traceback" not in text


def test_server_forwards_export_to_capable_policy(monkeypatch):
    from vmware_policy import serve

    server = importlib.import_module(PACKAGE + ".mcp_server.server")
    monkeypatch.setattr(server, "_exit_on_stop_signals", lambda: None)
    calls = []

    def capable(app, *, deployment_evidence=None, **kwargs):
        calls.append(deployment_evidence)

    monkeypatch.setattr(serve, "run_server", capable)
    server.main(deployment_evidence="new.json")
    assert calls == ["new.json"]


def test_help_does_not_require_new_policy_api(monkeypatch, capsys):
    monkeypatch.setitem(
        sys.modules, "vmware_policy.preflight", ModuleType("vmware_policy.preflight")
    )
    entry = importlib.import_module(PACKAGE + ".deployment")
    assert entry.main(["--help"]) == 0
    text = capsys.readouterr().out
    assert "--manifest" in text and "--format" in text
