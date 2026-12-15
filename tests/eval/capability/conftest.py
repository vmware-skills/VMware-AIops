"""Capability runs write fresh run evidence, not the tracked score baseline.

Set VMWARE_CAPABILITY_OUTPUT to an explicit file outside the source tree to
retain measurements; otherwise use pytest's temporary run directory. Updating
tracked _scores.json is a separate reviewed action, never a test side effect.
"""

from __future__ import annotations

import asyncio
import importlib
import sys
from typing import Any

import pytest

from ._scoring import ScoreBoard, score_output_path
from ._skill import SERVER_MODULE, get_server

#: Prefix of the server modules re-imported by ``load_tools``.
_SERVER_PREFIX = SERVER_MODULE.split(".")[0] + ".mcp_server"


def load_tools(read_only: bool = False) -> tuple[Any, ...]:
    """Import the MCP server fresh and return the tools it registers.

    Re-imports rather than reusing the loaded module because the tools register
    themselves onto the registry at import time. The original module objects are
    restored afterwards — deleting them would leave other test files
    monkeypatching a module nobody imports any more, and their patches would
    silently stop applying.
    """
    saved = {n: m for n, m in sys.modules.items() if n.startswith(_SERVER_PREFIX)}
    try:
        for name in list(saved):
            del sys.modules[name]
        mod = importlib.import_module(SERVER_MODULE)
        return tuple(asyncio.run(get_server(mod).list_tools()))
    finally:
        for name in [n for n in sys.modules if n.startswith(_SERVER_PREFIX)]:
            del sys.modules[name]
        sys.modules.update(saved)


@pytest.fixture(scope="session")
def board(tmp_path_factory) -> Any:
    b = ScoreBoard()
    yield b
    b.write(score_output_path(tmp_path_factory.mktemp("capability-scores")))


@pytest.fixture(scope="session")
def tools() -> tuple[Any, ...]:
    """Every tool the real FastMCP registry exposes, as the agent would see it.

    Read from ``mcp.list_tools()`` rather than from the source, because the
    registry is the only thing that reflects decorators, gating, and the schema
    FastMCP actually derives from each signature — which is what lands in the
    model's context, not the docstring as written.
    """
    return load_tools(read_only=False)
