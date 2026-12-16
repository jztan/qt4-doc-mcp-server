from __future__ import annotations

import importlib
import logging
import sys

from mcp.server.fastmcp import FastMCP

logger = logging.getLogger(__name__)

mcp = FastMCP("qt4_doc_mcp_server")


def set_instructions(instructions: str) -> None:
    """Set the instructions the server sends to clients.

    FastMCP takes instructions only when it is created and exposes them
    read-only; the low-level server sends them when a client connects, so
    setting them before the server runs is enough.
    """
    mcp._mcp_server.instructions = instructions


def ensure_tools_loaded() -> None:
    """Ensure built-in MCP tools are imported and registered."""
    module_name = "qt4_doc_mcp_server.tools"
    if module_name in sys.modules:
        return
    try:
        importlib.import_module(module_name)
    except Exception:  # pragma: no cover - import-time failure
        logger.exception("Failed to import MCP tools: %s", module_name)
        raise


# Load tools at import so any entry point using mcp has them registered.
ensure_tools_loaded()
