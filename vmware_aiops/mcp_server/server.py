"""MCP server wrapping VMware AIops operations.

This module exposes VMware vCenter/ESXi VM lifecycle, deployment, cluster
management, guest operations, and datastore browsing tools via the Model
Context Protocol (MCP) using stdio transport.  It acts as a thin adapter
layer — each ``@mcp.tool()`` function (defined in ``vmware_aiops/mcp_server/tools/``)
simply delegates to the corresponding function in the ``vmware_aiops``
package.

For read-only monitoring (inventory, alarms, events, VM info), use the
companion skill ``vmware-monitor``.  For storage management (iSCSI, vSAN),
use ``vmware-storage``.  For Tanzu Kubernetes, use ``vmware-vks``.

Tool categories
---------------
* **Read-only** (no side effects): browse_*, scan_*
* **Write / Deploy** (mutate state): vm_power_*, deploy_*, attach_*,
  batch_*, convert_*, cluster_*  — should be gated by the AI agent's
  confirmation flow.

Module layout
-------------
* ``vmware_aiops/mcp_server/_shared.py`` — the shared ``mcp`` (FastMCP) instance, the
  connection helper, ``_safe_error``, and the ``@tool_errors`` decorator.
* ``vmware_aiops/mcp_server/tools/*.py`` — one module per tool category; importing each
  registers its ``@mcp.tool()`` functions onto the shared ``mcp`` instance.
* this file — re-exports ``mcp`` and exposes ``main()`` (the ``vmware-aiops-mcp``
  console script and the ``vmware-aiops mcp`` subcommand both call it).

Security considerations
-----------------------
* **Credential handling**: Credentials are loaded from environment
  variables / ``.env`` file — never passed via MCP messages.
* **Transport**: Uses stdio transport (local only); no network listener.
* **Destructive ops**: Deploy and batch operations create VMs and consume
  resources; confirmation is recommended before execution.
* **Prompt injection defense**: Datastore file names/paths are sanitized
  via ``_sanitize()`` to strip control characters.

Source: https://github.com/vmware-skills/VMware-AIops
License: MIT
"""

import logging
from typing import Optional

from vmware_policy import describe_tool_parameters

from vmware_aiops.mcp_server._shared import _safe_error, mcp, tool_errors

# Importing the tool modules registers every @mcp.tool() onto the shared
# `mcp` instance above. Order does not matter; each module is self-contained.
from vmware_aiops.mcp_server.tools import (  # noqa: F401 — imported for registration side effects
    access,
    alarm,
    cluster,
    datastore,
    deploy,
    guest,
    lcm,
    network,
    plan,
    summary,
    ttl,
    vm,
)

__all__ = ["mcp", "main", "_safe_error", "tool_errors"]


# ---------------------------------------------------------------------------
# Environment declaration
# ---------------------------------------------------------------------------

# The environment resolver lives in policy_environment so the CLI registers
# it too (its @guarded writes go through the same guard()); importing it here
# registers it for the MCP surface.
from vmware_aiops.policy_environment import _cached_config, _environment_for  # noqa: E402,F401

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


#: How long a stop signal waits for the session logout before exiting anyway.
#: A logout to a vCenter that answers takes well under a second.
_STOP_LOGOUT_SECONDS = 5.0


def _exit_on_stop_signals() -> None:
    """Turn the signals a client stops this server with into a normal exit.

    Claude Code stops a stdio MCP server with SIGINT and then SIGTERM about a
    millisecond later (measured 2026-09-15). Python's default SIGTERM ends the
    process on the spot, before ``atexit`` runs, so the ``Disconnect`` the
    connection layer registered never happened and every conversation left its
    vCenter/ESXi session open. ``SystemExit`` is not enough: raised from the
    handler it unwinds the event loop, but interpreter shutdown then waits for
    anyio's worker thread blocked
    reading stdin, which the client keeps open, so ``atexit`` still never ran
    (independent review, 2026-09-15; a test driving the real stdio loop hung in
    all five skills). So the first stop signal ignores the rest, runs the
    ``atexit`` callbacks, and leaves with ``os._exit`` — nothing waits on that
    thread. The callbacks run on a worker thread with a deadline: pyVmomi
    connects with ``httpConnectionTimeout=None``, so a logout to a vCenter that
    stopped answering, or one waiting on the SOAP stub lock a tool call held
    when the signal landed, otherwise left a server that ignored every stop
    signal and only SIGKILL ended (second independent review, 2026-09-15).
    """
    import atexit
    import os
    import signal
    import threading

    stop_signals = [
        getattr(signal, name) for name in ("SIGINT", "SIGTERM", "SIGHUP") if hasattr(signal, name)
    ]

    # Prepare cleanup before installing handlers: a signal can interrupt the
    # main thread while it holds threading's registry lock. Creating a new
    # thread from that handler would prevent the cleanup worker from starting.
    logout_requested = threading.Event()
    logout_ready = threading.Event()
    logout_done = threading.Event()

    def _logout_on_request() -> None:
        logout_ready.set()
        logout_requested.wait()  # daemon waits for this server's lifetime
        try:
            atexit._run_exitfuncs()
        finally:
            # Completion must not depend on Thread._delete acquiring the
            # registry lock still held by the interrupted main thread.
            logout_done.set()

    logout = threading.Thread(
        target=_logout_on_request, name="logout-on-stop", daemon=True
    )
    logout.start()
    if not logout_ready.wait(_STOP_LOGOUT_SECONDS):
        raise SystemExit(
            "Session cleanup worker did not become ready. "
            "Restart the MCP server and check local thread limits."
        )

    def _stop(signum: int, _frame: object) -> None:
        for sig in stop_signals:
            signal.signal(sig, signal.SIG_IGN)
        try:
            logout_requested.set()
            if not logout_done.wait(_STOP_LOGOUT_SECONDS):
                # Non-blocking, straight to fd 2: a client that keeps stderr open
                # but stops reading it would otherwise park this write, and the
                # exit, on a full pipe (independent review, 2026-09-15). A
                # message that cannot be written is dropped — exiting matters more.
                message = (
                    f"Session logout did not finish within {_STOP_LOGOUT_SECONDS:.0f}s; "
                    "exiting without it. vCenter or ESXi ends the session when it "
                    "idles out.\n"
                )
                try:
                    os.set_blocking(2, False)
                    os.write(2, message.encode("utf-8", "replace"))
                except OSError:
                    pass
        finally:
            os._exit(128 + signum)

    for sig in stop_signals:
        signal.signal(sig, _stop)


def main(
    expose: Optional[str] = None,
    allow_write: Optional[str] = None,
    transport: Optional[str] = None,
    host: Optional[str] = None,
    port: Optional[int] = None,
    cert: Optional[str] = None,
    key: Optional[str] = None,
    public_name: Optional[str] = None,
    token_file: Optional[str] = None,
    deployment_evidence: Optional[str] = None,
) -> None:
    """Run the MCP server over stdio."""
    logging.basicConfig(level=logging.INFO)
    _exit_on_stop_signals()
    from vmware_policy.serve import run_server
    extra = {}
    if deployment_evidence is not None:
        import inspect
        import sys
        if "deployment_evidence" not in inspect.signature(run_server).parameters:
            print(
                "Deployment evidence requires the reviewed paired Policy candidate. "
                "Install it from the acceptance kit before starting with this option.",
                file=sys.stderr,
            )
            raise SystemExit(2)
        extra["deployment_evidence"] = deployment_evidence
    run_server(
        mcp,
        skill="aiops",
        expose=expose, allow_write=allow_write, transport=transport, host=host, port=port,
        cert=cert, key=key, public_name=public_name, token_file=token_file,
        pooled=True,
        **extra,
    )

# The docstrings above are the schema. `describe_tool_parameters` copies each
# `Args:` entry into the JSON schema an agent actually reads, and closes the
# object. Without it every parameter reaches the model as a bare name and a
# type, which is how a wrong guess becomes an unfiltered result or a silent
# zero-row answer instead of an error (real-hardware round, 2026-08-30).
_DESCRIBED_PARAMS = describe_tool_parameters(mcp._tool_manager._tools)
