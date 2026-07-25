"""Entrypoint for the Qlik Cloud admin MCP server.

Builds the object graph and starts the stdio transport. No API logic lives here.

Nothing is ever written to stdout: that is the MCP JSON-RPC channel. All logging
goes to stderr (see qlik_admin_mcp.client.configure_logging).
"""

import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from qlik_admin_mcp.auth.session import UserSessionProvider
from qlik_admin_mcp.auth.storage import SessionStore
from qlik_admin_mcp.client import QlikClient, configure_logging
from qlik_admin_mcp.config import Config, ignored_credential_vars
from qlik_admin_mcp.errors import ConfigError
from qlik_admin_mcp.tools import register_tools

load_dotenv()
configure_logging(os.getenv("QLIK_LOG_LEVEL", "INFO"))
log = logging.getLogger("qlik_admin_mcp.server")

for _name in ignored_credential_vars():
    log.info(
        "%s is set but ignored: this version signs each user in with their own "
        "Qlik Cloud account. See the upgrade notes in README.md.",
        _name,
    )

# A bad configuration must not kill the process. Claude Desktop renders a server
# that exits as a dead connector with no explanation, which is strictly worse than
# a server that starts and explains itself on the first tool call.
_config = None
_config_error = None
try:
    _config = Config.from_env()
except ConfigError as exc:
    _config_error = str(exc)
    log.warning("not configured yet: %s", _config_error)

_client = None
_session = None
if _config is not None:
    _session = UserSessionProvider(_config, SessionStore())
    _client = QlikClient(_config, _session)
    _session.attach_transport(_client)


@asynccontextmanager
async def _lifespan(_server: FastMCP):
    try:
        yield {}
    finally:
        if _client is not None:
            await _client.aclose()


mcp = FastMCP("qlik-cloud-admin", lifespan=_lifespan)
register_tools(mcp, client=_client, session=_session, config_error=_config_error)


if __name__ == "__main__":
    mcp.run(transport="stdio")
