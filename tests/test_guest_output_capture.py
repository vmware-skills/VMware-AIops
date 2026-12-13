"""run_vm_guest_command_with_output must actually return the guest's output.

``guest_exec_with_output`` captures output by redirecting the command to a
temp file in the guest, downloading it with ``guest_download``, then reading
it.  ``guest_download`` refuses an existing local destination unless
``overwrite=True`` — a guard added so an agent's invented path cannot clobber
a file.  The capture path used to hand ``guest_download`` a local path it had
just created with ``NamedTemporaryFile``, so the guard refused every transfer
and the resulting exception was swallowed: the tool returned ``exit_code`` 0
with an empty ``stdout`` for every command on every guest.  Empty output reads
as "the command printed nothing", which is how the bug survived.

These tests drive the ops function with a ``guest_download`` fake that
reproduces the real guard, so a capture path that pre-creates the destination
fails exactly the way the production path did.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from vmware_aiops.ops import guest_ops

CONTENT = "HELLO_FROM_GUEST\nuid=1000(wei) gid=1000(wei)\n"


@pytest.fixture
def fake_guest(monkeypatch):
    """A VM mock plus recorders for the two ops the capture path calls."""
    vm = MagicMock(name="vm")
    vm.guest.guestFamily = "linuxGuest"
    calls: dict[str, list] = {"exec": [], "download": []}

    monkeypatch.setattr(
        guest_ops, "_require_vm_with_tools",
        lambda _si, _name, **kw: vm,
    )
    monkeypatch.setattr(guest_ops, "_detect_shell", lambda _vm: ("/bin/bash", "-c"))

    def fake_exec(_si, _name, program, _user, _password, *, arguments="", **_kw):
        calls["exec"].append({"program": program, "arguments": arguments})
        return {"exit_code": 0, "stdout": "", "stderr": "", "timed_out": False,
                "command": program, "pid": 11}

    def fake_download(_si, _name, guest_path, local_path, _user, _password, **_kw):
        # Reproduce guest_download's own refusal: an existing destination is
        # never clobbered.  A capture path that pre-creates local_path fails
        # here, exactly as it did against the real implementation.
        if Path(local_path).exists():
            raise ValueError(
                "Refusing to replace an existing file; pass overwrite=True to replace it."
            )
        calls["download"].append({"guest_path": guest_path, "local_path": local_path})
        Path(local_path).write_text(CONTENT, encoding="utf-8")
        return "Downloaded"

    monkeypatch.setattr(guest_ops, "guest_exec", fake_exec)
    monkeypatch.setattr(guest_ops, "guest_download", fake_download)
    return calls


def test_capture_returns_the_guest_output(fake_guest):
    """The text the command wrote into the guest temp file reaches the caller."""
    result = guest_ops.guest_exec_with_output(
        MagicMock(name="si"), "Open-test", "echo HELLO_FROM_GUEST; id", "wei", "pw",
    )

    assert result["exit_code"] == 0
    assert result["stdout"] == CONTENT.strip()
    assert result["stderr"] == ""
    assert result["os_family"] == "linuxGuest"

    download = fake_guest["download"][0]
    assert download["guest_path"].startswith("/tmp/.vmops_")
    # The download destination must not exist when guest_download is asked to
    # write it: its default contract refuses to replace an existing file.
    assert not Path(download["local_path"]).exists()


def test_capture_reports_a_download_failure_instead_of_an_empty_stdout(fake_guest, monkeypatch):
    """A transfer that fails says so; it does not look like "no output"."""

    def broken_download(_si, _name, _guest_path, _local_path, _user, _password, **_kw):
        raise ValueError("guest file is not readable")

    monkeypatch.setattr(guest_ops, "guest_download", broken_download)

    result = guest_ops.guest_exec_with_output(
        MagicMock(name="si"), "Open-test", "echo hi", "wei", "pw",
    )

    assert result["exit_code"] == 0
    assert result["stdout"] == ""
    assert "Could not retrieve output file" in result["stderr"]


def test_capture_failure_never_exposes_transfer_details(fake_guest, monkeypatch, caplog):
    marker = "SYNTHETIC_CAPTURE_TICKET_DO_NOT_RETURN"
    def fail(*args, **kwargs):
        raise RuntimeError("https://example.invalid/guestFile?ticket=" + marker)
    monkeypatch.setattr(guest_ops, "guest_download", fail)
    result = guest_ops.guest_exec_with_output(
        MagicMock(name="si"), "Open-test", "echo hi", "wei", "pw",
    )
    assert marker not in str(result)
    assert marker not in caplog.text
    assert "Could not retrieve output" in result["stderr"]
