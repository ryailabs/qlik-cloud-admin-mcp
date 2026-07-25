"""Tool registration.

Tools stay thin: parse arguments, call the client, format the result. Every tool
description states that it acts with the signed-in user's own permissions — that is
honesty for the user, not the security control. The control is that no privileged
credential exists (specs/005-permission-fidelity.md).
"""

from __future__ import annotations

from typing import Callable

from mcp.server.fastmcp import FastMCP

from ..auth.session import UserSessionProvider
from ..client import QlikClient

# Appended to the generic REST tool descriptions.
PERMISSION_NOTE = (
    "Runs as the signed-in Qlik Cloud user, with exactly their permissions. If they "
    "cannot do this in the Qlik hub, it fails here too and cannot be elevated."
)


def register_tools(
    mcp: FastMCP,
    *,
    client: QlikClient | None,
    session: UserSessionProvider | None,
    config_error: str | None = None,
) -> None:
    """Register every tool.

    Tools are registered even when configuration is missing, so the explanation
    reaches the user in the conversation instead of only in a log file.
    """
    from . import assistants, data_products, governance, rest
    from . import session as session_tools

    guard = _make_guard(config_error)
    session_tools.register(mcp, client=client, session=session, guard=guard)
    rest.register(mcp, client=client, guard=guard)
    governance.register(mcp, client=client, guard=guard)
    assistants.register(mcp, client=client, guard=guard)
    data_products.register(mcp, client=client, guard=guard)


def _make_guard(config_error: str | None) -> Callable[[], str | None]:
    def guard() -> str | None:
        return config_error

    return guard
