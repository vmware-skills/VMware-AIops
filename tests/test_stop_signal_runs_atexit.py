"""Stopping the real MCP server must run atexit — that is the session logout.

Claude Code stops a stdio MCP server with SIGINT and then SIGTERM about a
millisecond later, while stdin is still open (measured 2026-09-15). With Python's
default handlers the process died before atexit, so every conversation left a
vSphere session open. A first fix — raise SystemExit from the handler — passed a
test that replaced ``mcp.run`` with a sleep, but against the real stdio loop the
interpreter then waited forever on anyio's stdin reader thread and atexit still
never ran (independent review). So this test starts the real server with stdin
held open, completes the MCP handshake, and sends the same signals the client does.

The second fix ignored further stop signals while the logout ran, with no limit.
pyVmomi connects with ``httpConnectionTimeout=None``, so a logout to a vCenter
that stopped answering waits indefinitely, and the server could then only be
ended with SIGKILL (second independent review, 2026-09-15). The logout now has a
deadline, and the last test here holds a logout open for ten minutes.
"""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import textwrap
import time

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal delivery")

MODULE = "vmware_aiops.mcp_server"

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "stop-signal-test", "version": "0"},
    },
}

STOPPED = (128 + signal.SIGINT, 128 + signal.SIGTERM)


def _read_reply(proc: subprocess.Popen, timeout: float) -> bytes:
    deadline = time.monotonic() + timeout
    buf = b""
    while b"\n" not in buf and time.monotonic() < deadline:
        ready, _, _ = select.select([proc.stdout], [], [], max(0.0, deadline - time.monotonic()))
        if not ready:
            break
        chunk = os.read(proc.stdout.fileno(), 65536)
        if not chunk:
            break
        buf += chunk
    return buf


def _stop_real_server(tmp_path, code: str, signals: tuple[str, ...], wait_s: float):
    """Start the server, finish the handshake, send ``signals``; return (rc, log, seconds)."""
    # Register without a timer thread; dump only after the original deadline.
    code = (
        "import faulthandler, signal\n"
        "faulthandler.register(signal.SIGUSR2, all_threads=True)\n" + code
    )
    timed_out = False
    with open(tmp_path / "stderr.log", "wb") as stderr:
        proc = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=stderr,
            env=dict(os.environ),
        )
        try:
            proc.stdin.write((json.dumps(INITIALIZE) + "\n").encode("utf-8"))
            proc.stdin.flush()
            reply = _read_reply(proc, timeout=60)
            assert b'"id":1' in reply.replace(b" ", b""), f"no initialize reply: {reply[:300]!r}"
            started = time.monotonic()
            for name in signals:
                proc.send_signal(getattr(signal, name))
                time.sleep(0.001)
            try:
                proc.wait(timeout=wait_s)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    proc.send_signal(signal.SIGUSR2)
                    time.sleep(0.05)
                except ProcessLookupError:
                    pass
            seconds = time.monotonic() - started
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stdin.close()
    log = (tmp_path / "stderr.log").read_text(encoding="utf-8", errors="replace")[-12000:]
    if timed_out:
        pytest.fail(
            f"server still running {wait_s:.0f}s after the stop signals; "
            f"cleanup exit={proc.returncode}\n{log}"
        )
    return proc.returncode, log, seconds


@pytest.mark.parametrize(
    "signals", [("SIGINT", "SIGTERM"), ("SIGTERM",)], ids=["int-then-term", "term"]
)
def test_stop_signals_run_atexit_on_the_real_server(tmp_path, signals):
    marker = tmp_path / "atexit-ran"
    code = textwrap.dedent(
        f"""
        import atexit
        from {MODULE} import server
        atexit.register(lambda: open({str(marker)!r}, "w", encoding="utf-8").write("ok"))
        server.main()
        """
    )
    rc, log, _seconds = _stop_real_server(tmp_path, code, signals, wait_s=20)
    assert marker.exists(), f"atexit did not run (rc={rc}): {log}"
    assert rc in STOPPED, log


def test_a_hung_logout_cannot_keep_the_server_alive(tmp_path):
    """A logout to a vCenter that stopped answering must not outlive the deadline."""
    started = tmp_path / "logout-started"
    code = textwrap.dedent(
        f"""
        import atexit
        import time
        from {MODULE} import server

        def _logout_to_a_vcenter_that_stopped_answering():
            open({str(started)!r}, "w", encoding="utf-8").write("ok")
            time.sleep(600)

        atexit.register(_logout_to_a_vcenter_that_stopped_answering)
        server.main()
        """
    )
    rc, log, seconds = _stop_real_server(tmp_path, code, ("SIGINT", "SIGTERM"), wait_s=30)
    assert started.exists(), f"the logout never started (rc={rc}): {log}"
    assert rc in STOPPED, log
    # The deadline is 5 s; the margin absorbs a slow CI host, not a longer deadline.
    assert seconds < 15, f"exited only after {seconds:.1f}s"
    assert "did not finish within" in log, log


def test_a_second_stop_signal_does_not_reenter_the_logout_window(tmp_path):
    """The stop signal right after the first must not re-enter ``_stop``.

    Claude Code sends SIGINT and then SIGTERM about a millisecond apart. If
    ``_stop`` does not ignore the remaining stop signals, the SIGTERM handler
    re-enters while the first handler waits for the logout: it runs the atexit
    callbacks a second time and exits reporting SIGTERM instead of SIGINT.
    Removing the ``signal.SIG_IGN`` loop makes this test red -- two logouts and
    ``rc == 128 + SIGTERM`` -- so a logout that finishes well inside the
    deadline makes both consequences visible.
    """
    logout = tmp_path / "logout"
    code = textwrap.dedent(
        f"""
        import atexit
        import time
        from {MODULE} import server

        def _logout():
            with open({str(logout)!r}, "a", encoding="utf-8") as fh:
                fh.write("start\\n")
            time.sleep(0.8)
            with open({str(logout)!r}, "a", encoding="utf-8") as fh:
                fh.write("done\\n")

        atexit.register(_logout)
        server.main()
        """
    )
    rc, log, _seconds = _stop_real_server(tmp_path, code, ("SIGINT", "SIGTERM"), wait_s=20)
    runs = logout.read_text(encoding="utf-8").splitlines() if logout.exists() else []
    assert runs.count("start") == 1, f"the second stop signal ran the logout again (rc={rc}): {log}"
    assert runs.count("done") == 1, (
        f"the second stop signal cut the logout window short (rc={rc}): {log}"
    )
    assert rc == 128 + signal.SIGINT, (
        "the second stop signal changed the reported exit code "
        f"(rc={rc}, expected {128 + signal.SIGINT}): {log}"
    )


def test_stop_runs_callbacks_while_the_thread_registry_lock_is_held(tmp_path):
    """A signal may interrupt the main thread in a threading critical section.

    A new logout thread cannot enter its run function while this lock is held;
    cleanup must be ready before a signal, not created from the signal handler.
    """
    marker = tmp_path / "cleanup-with-thread-lock"
    code = textwrap.dedent(
        f"""
        import atexit
        import signal
        import threading
        from {MODULE} import server

        atexit.register(lambda: open({str(marker)!r}, "w", encoding="utf-8").write("ok"))
        server._exit_on_stop_signals()
        with threading._active_limbo_lock:
            signal.raise_signal(signal.SIGTERM)
        """
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
        env=dict(os.environ), timeout=15,
    )
    assert marker.exists(), f"cleanup could not run under the thread lock: {result.stderr}"
    assert result.returncode == 128 + signal.SIGTERM, result.stderr


def test_server_refuses_startup_if_cleanup_worker_never_becomes_ready(monkeypatch):
    import importlib
    import threading

    server = importlib.import_module(MODULE + ".server")
    registered = []

    class NeverStarted:
        def start(self):
            pass

    monkeypatch.setattr(threading, "Thread", lambda **kwargs: NeverStarted())
    monkeypatch.setattr(server, "_STOP_LOGOUT_SECONDS", 0.01)
    monkeypatch.setattr(signal, "signal", lambda *args: registered.append(args))
    with pytest.raises(SystemExit, match="cleanup worker"):
        server._exit_on_stop_signals()
    assert registered == [], "stop handlers must not be installed without a ready cleanup worker"


def test_stop_timeout_preserves_child_stderr_and_thread_stack(tmp_path):
    code = textwrap.dedent(
        """
        import json
        import signal
        import sys
        import time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        sys.stdin.readline()
        print(json.dumps({"jsonrpc": "2.0", "id": 1, "result": {}}), flush=True)
        print("controlled-timeout-evidence", file=sys.stderr, flush=True)
        time.sleep(60)
        """
    )
    with pytest.raises(pytest.fail.Exception) as failure:
        _stop_real_server(tmp_path, code, ("SIGTERM",), wait_s=0.1)
    message = str(failure.value)
    assert "server still running" in message
    assert "controlled-timeout-evidence" in message
    assert "most recent call first" in message and 'File "<string>"' in message


@pytest.mark.parametrize("sample", range(32))
def test_repeat_real_server_term_for_stall_diagnosis(tmp_path, sample):
    """Investigation-only samples; preserve each original exit/callback assertion."""
    test_stop_signals_run_atexit_on_the_real_server(tmp_path, ("SIGTERM",))
