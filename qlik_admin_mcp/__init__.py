"""Local MCP server for Qlik Cloud admin and governance operations.

Every request is made with the signed-in user's own OAuth2 access token, so the
tenant applies that user's permissions. See specs/005-permission-fidelity.md.
"""

__version__ = "0.4.0"
USER_AGENT = f"qlik-cloud-admin-mcp/{__version__}"
