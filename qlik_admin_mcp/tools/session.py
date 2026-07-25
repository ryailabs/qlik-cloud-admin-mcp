"""Sign in, sign out, and health."""

from __future__ import annotations

import logging
from typing import Callable

from mcp.server.fastmcp import FastMCP

from ..auth.session import UserSessionProvider
from ..client import QlikClient
from ..errors import AuthRequiredError, QlikError, format_error

log = logging.getLogger(__name__)

RECYCLE_BIN_NAME = "Recycle Bin"


def register(
    mcp: FastMCP,
    *,
    client: QlikClient | None,
    session: UserSessionProvider | None,
    guard: Callable[[], str | None],
) -> None:
    @mcp.tool()
    async def qlikcloud_login(force: bool = False, switch_account: bool = False) -> str:
        """Sign in to Qlik Cloud as yourself, in your browser.

        Opens your browser so you can authorize this server as your own Qlik Cloud
        account. Qlik shows an "authorize this application" consent screen the first
        time for an account - approve it. Everything this server does afterwards uses
        your identity and your permissions.

        Call this when a tool says you are not signed in, or when the user asks to
        sign in or switch accounts. Do not call it speculatively: it opens a browser
        window.

        Args:
            force: Sign in again even if a session already exists.
            switch_account: Ask Qlik to re-authenticate instead of reusing whatever
                account the browser is already signed in as. Use this when the user
                wants to sign in as somebody else; it implies force.
        """
        if (blocked := guard()) is not None:
            return blocked
        assert session is not None
        try:
            result = await session.login(
                force=force or switch_account, prompt_login=switch_account
            )
        except QlikError as exc:
            return format_error(exc)

        if result["status"] == "already-signed-in":
            return (
                f"Already signed in as {result['user_name']} ({result['user_id']}).\n"
                "Pass force=True to sign in as a different account."
            )

        lines = [
            f"Signed in as {result['user_name']} ({result['user_id']}).",
            f"Scopes granted: {' '.join(result['scopes']) or '(none reported)'}",
            "This server now acts with your Qlik Cloud permissions and cannot exceed them.",
        ]
        if force and not switch_account:
            lines.append(
                "If this is the same account you were using, your browser reused an "
                "existing Qlik session. Run this again with switch_account=True to "
                "force Qlik to ask which account to use."
            )
        return "\n".join(lines)

    @mcp.tool()
    async def qlikcloud_logout(all_accounts: bool = False) -> str:
        """Sign out of Qlik Cloud and remove the stored session.

        Revokes this server's token with the tenant and deletes the locally stored
        session. The next call will need qlikcloud_login again. This server holds no
        credential of its own and no permissions beyond the signed-in user's, so
        signing out removes its access to Qlik Cloud entirely.

        Args:
            all_accounts: Also remove every other stored account for this tenant.
        """
        if (blocked := guard()) is not None:
            return blocked
        assert session is not None
        try:
            result = await session.logout(all_accounts=all_accounts)
        except QlikError as exc:
            return format_error(exc)

        if result["status"] == "not-signed-in":
            return "Not signed in — nothing to do."

        who = result.get("user_name") or "the stored account"
        lines = [f"Signed out {who}. Sessions removed: {result['sessions_removed']}."]
        if result.get("revoked"):
            lines.append(f"Token revoked with the tenant ({result.get('revoke_detail')}).")
        else:
            lines.append(
                "Local session cleared, but the token could not be revoked "
                f"server-side ({result.get('revoke_detail') or 'no detail'}). It may "
                "stay valid until it expires."
            )
        lines.append("Run qlikcloud_login to sign in again.")
        return "\n".join(lines)

    @mcp.tool()
    async def qlikcloud_health() -> str:
        """Check the connection, and report which Qlik Cloud account is in use.

        Run this first when anything looks wrong. Reports the tenant, the signed-in
        identity and its roles, where the session is stored, and when the access token
        refreshes. Everything runs with that user's own permissions; a non-admin
        identity with few roles is normal and not a fault, because this server
        deliberately holds no elevated access.
        """
        if (blocked := guard()) is not None:
            return blocked
        assert session is not None and client is not None

        cfg = session._config  # noqa: SLF001 - health reports on its own wiring
        lines = [
            f"Tenant           : {cfg.tenant_url}",
            f"OAuth client id  : {cfg.client_id}",
            "Auth mode        : OAuth2 authorization code + PKCE, per user (public client)",
            f"Session storage  : {session._store.backend}",  # noqa: SLF001
        ]

        current = session.current_session()
        if current is None:
            lines.append("Signed in        : no — run qlikcloud_login")
            return "\n".join(lines)

        try:
            await session.headers()
        except AuthRequiredError as exc:
            lines.append(f"Signed in        : session expired — {exc}")
            return "\n".join(lines)
        except QlikError as exc:
            lines.append(f"Signed in        : token refresh failed — {format_error(exc)}")
            return "\n".join(lines)

        remaining = session.seconds_until_refresh()
        if remaining is not None:
            lines.append(f"Access token     : refreshes in {int(remaining // 60)} min")

        try:
            me = await client.get("/api/v1/users/me")
            record = me.json if isinstance(me.json, dict) else {}
            roles = record.get("roles") or []
            lines += [
                f"Signed in as     : {record.get('name')} ({record.get('id')})",
                f"Subject          : {record.get('subject')}",
                f"Roles            : {', '.join(roles) if roles else '(none)'}",
            ]
        except QlikError as exc:
            lines.append(f"users/me         : {format_error(exc)}")

        others = [
            s for s in session._store.list_sessions(cfg.tenant_url, cfg.client_id)  # noqa: SLF001
            if not s["active"]
        ]
        if others:
            names = ", ".join(f"{s['user_name']}" for s in others)
            lines.append(f"Other accounts   : {names} (switch with qlikcloud_login force=True)")

        try:
            spaces = await client.get("/api/v1/spaces", params={"name": RECYCLE_BIN_NAME})
            match = [s for s in spaces.data if s.get("name") == RECYCLE_BIN_NAME]
            lines.append(
                f"Recycle Bin space: visible ({match[0]['id']})"
                if match
                else "Recycle Bin space: not visible to you — either it does not exist or "
                "your account cannot see it. qlikcloud_delete needs it."
            )
        except QlikError as exc:
            lines.append(f"Recycle Bin space: could not check — {format_error(exc)}")

        return "\n".join(lines)
