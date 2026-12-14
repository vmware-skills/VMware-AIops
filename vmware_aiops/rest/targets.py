"""One REST client per target, shared by every tool call on it.

A :class:`VsphereRest` carries an authenticated session; building a fresh one per
tool call would log in and out on every read and could hit vCenter's concurrent
session limit in a fleet-wide loop. Caching one per target keeps the session,
and the client already re-authenticates once on a 401, so an expired session
heals itself.

The cache key includes the connection identity (name, host, port, username),
not the target name alone: a caller using a different config file that names a
different host has to get a different client, or a request would go to the
wrong vCenter while the error text names the right one (形态 #6). When the
identity changes under an existing name, the stale client is closed before it
is replaced.
"""

from __future__ import annotations

import atexit
import threading
from typing import TYPE_CHECKING

from vmware_aiops.config import TargetConfig, load_config
from vmware_aiops.rest.client import VsphereRest

if TYPE_CHECKING:
    from vmware_aiops.config import AppConfig

_clients: dict[tuple[str, str, int, str, bool], VsphereRest] = {}
_lock = threading.Lock()


def _key(target: TargetConfig) -> tuple[str, str, int, str, bool]:
    """Connection identity: a different verify_ssl must not reuse a session built
    for the other trust posture."""
    return (target.name, target.host, target.port, target.username, target.verify_ssl)


def rest_for(target: TargetConfig) -> VsphereRest:
    """The process-wide REST client for ``target``, created on first use."""
    key = _key(target)
    stale: list[VsphereRest] = []
    with _lock:
        client = _clients.get(key)
        if client is not None:
            return client
        # Same name, different connection: the previous client's credentials and
        # session belong to somewhere else now. Collected here, closed after the
        # lock is released: close() is a network call.
        for old_key in [k for k in _clients if k[0] == target.name]:
            stale.append(_clients.pop(old_key))
        client = VsphereRest(target)
        _clients[key] = client
    for old in stale:
        old.close()
    return client


def rest_for_name(name: str | None = None, *, config: AppConfig | None = None) -> VsphereRest:
    """Resolve ``name`` (default target when None) and return its REST client.

    ``config`` lets the CLI honour ``--config``; MCP callers omit it and get
    ``load_config()``, which resolves the path the same way the connection layer
    does (explicit arg, env var, default).
    """
    cfg = config if config is not None else load_config()
    target = cfg.get_target(name) if name else cfg.default_target
    return rest_for(target)


def close_all() -> None:
    """Log every cached session out. Used by tests; harmless at any time."""
    with _lock:
        clients = list(_clients.values())
        _clients.clear()
    for client in clients:
        client.close()


# A cached session lives until vCenter's idle timeout without this: a long-lived
# MCP server would otherwise leave one logged-in session per target behind after
# it exits. ``close_all`` holds no closures, so nothing is pinned by this.
atexit.register(close_all)
