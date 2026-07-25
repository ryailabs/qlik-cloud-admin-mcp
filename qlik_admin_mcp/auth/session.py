"""The user's session: sign in, cache, refresh, sign out.

The only credential this holds is a token belonging to the person who signed in.
There is no code path here that can obtain a token for anybody else.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import webbrowser
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol

from ..config import SCOPES, Config
from ..errors import AuthError, AuthRequiredError, forget_secret, register_secret
from .pkce import (
    LoopbackListener,
    build_authorize_url,
    generate_pkce,
    new_state,
    state_matches,
)
from .storage import Session, SessionStore

log = logging.getLogger(__name__)

LOGIN_TIMEOUT_SECONDS = 300.0
_MIN_MARGIN = 60.0
_MAX_MARGIN = 300.0


class TokenTransport(Protocol):
    """The HTTP escape hatch the auth layer needs.

    Implemented by QlikClient as _request_unchecked: it skips both the auth layer
    (which would recurse) and the tool-level credential deny-list (which exists to
    stop *tools* reaching these endpoints, not the auth module).
    """

    async def unchecked(
        self,
        method: str,
        url: str,
        *,
        json_body: Any | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        ...


@dataclass
class _AccessToken:
    value: str
    token_type: str
    expires_at: float  # time.monotonic() deadline
    margin: float

    def usable(self) -> bool:
        return time.monotonic() < self.expires_at - self.margin


def _auth_scheme(token_type) -> str:
    """Canonical "Bearer" whatever casing the tenant used.

    This tenant answers with lowercase "bearer". RFC 6750 makes the scheme
    case-insensitive, but sending the canonical form means no proxy in the path
    has to be lenient about it. Anything that is not bearer is kept verbatim.
    """
    raw = str(token_type or "").strip()
    return "Bearer" if not raw or raw.lower() == "bearer" else raw


def refresh_margin(expires_in: float) -> float:
    """Seconds before expiry at which to refresh.

    Capped because this tenant issues 6-hour access tokens: an uncapped 10% margin
    would refresh 36 minutes early for no benefit.
    """
    return min(_MAX_MARGIN, max(_MIN_MARGIN, 0.1 * float(expires_in)))


class UserSessionProvider:
    """AuthProvider backed by an interactive user sign-in."""

    def __init__(
        self,
        config: Config,
        store: SessionStore,
        transport: TokenTransport | None = None,
    ) -> None:
        self._config = config
        self._store = store
        self._transport = transport
        self._token: _AccessToken | None = None
        self._session: Session | None = None
        self._lock = asyncio.Lock()

    def attach_transport(self, transport: TokenTransport) -> None:
        self._transport = transport

    # -- AuthProvider ---------------------------------------------------------

    async def headers(self) -> dict[str, str]:
        token = self._token
        if token is not None and token.usable():
            return {"Authorization": f"{token.token_type} {token.value}"}
        async with self._lock:
            token = self._token
            if token is not None and token.usable():  # another coroutine refreshed
                return {"Authorization": f"{token.token_type} {token.value}"}
            token = await self._refresh_locked()
        return {"Authorization": f"{token.token_type} {token.value}"}

    async def invalidate(self) -> None:
        self._token = None

    def describe(self) -> str:
        session = self.current_session()
        if session is None:
            return "not signed in"
        return f"signed in as {session.label()}"

    # -- session state --------------------------------------------------------

    def current_session(self) -> Session | None:
        if self._session is None:
            self._session = self._store.load_active(
                self._config.tenant_url, self._config.client_id
            )
        return self._session

    def seconds_until_refresh(self) -> float | None:
        if self._token is None:
            return None
        return max(0.0, self._token.expires_at - self._token.margin - time.monotonic())

    # -- refresh --------------------------------------------------------------

    async def _refresh_locked(self) -> _AccessToken:
        # Re-read from the store: a sibling process may have rotated the token
        # while this coroutine waited for the lock.
        session = self._store.load_active(self._config.tenant_url, self._config.client_id)
        self._session = session
        if session is None:
            raise AuthRequiredError()

        status, body = await self._post_token(
            {
                "grant_type": "refresh_token",
                "refresh_token": session.refresh_token,
                "client_id": self._config.client_id,
            }
        )
        if status != 200:
            error, description = _oauth_error(body)
            if error == "invalid_grant":
                self._store.delete(
                    session.tenant_url, session.client_id, session.user_id
                )
                self._session = None
                self._token = None
                raise AuthRequiredError(
                    "Your Qlik Cloud session has expired or was revoked. "
                    "Run qlikcloud_login to sign in again."
                )
            raise AuthError(
                f"Could not refresh the session ({status}"
                + (f" {error}" if error else "")
                + f"): {description or 'no detail returned'}. "
                "Run qlikcloud_login to sign in again."
            )

        payload = _json_or_error(body, "refresh response")
        token = self._store_access_token(payload)

        rotated = payload.get("refresh_token")
        if rotated and rotated != session.refresh_token:
            # Persist before handing the access token out: dropping a rotated
            # refresh token silently signs the user out at the next restart.
            old = session.refresh_token
            session.refresh_token = rotated
            self._store.save(session)
            forget_secret(old)
            log.debug("refresh token rotated and persisted")
        return token

    def _store_access_token(self, payload: dict) -> _AccessToken:
        value = payload.get("access_token")
        expires_in = payload.get("expires_in")
        if not value or not expires_in:
            raise AuthError(
                "Unexpected token response from the tenant: no access_token or "
                "expires_in. Run qlikcloud_login to sign in again."
            )
        register_secret(value)
        try:
            expires_in = float(expires_in)
        except (TypeError, ValueError) as exc:
            raise AuthError(f"tenant returned a non-numeric expires_in: {expires_in!r}") from exc
        token = _AccessToken(
            value=value,
            token_type=_auth_scheme(payload.get("token_type")),
            expires_at=time.monotonic() + expires_in,
            margin=refresh_margin(expires_in),
        )
        self._token = token
        return token

    # -- sign in --------------------------------------------------------------

    async def login(
        self,
        *,
        force: bool = False,
        prompt_login: bool = False,
        open_browser: bool = True,
        timeout: float = LOGIN_TIMEOUT_SECONDS,
    ) -> dict:
        """Run the browser sign-in. Returns a summary dict.

        The only place in this server that opens a browser.

        prompt_login asks the identity provider to re-authenticate rather than
        reuse the browser's current session, which is what makes switching to a
        different account possible without clearing cookies.
        """
        if not force:
            existing = self.current_session()
            if existing is not None:
                try:
                    await self.headers()
                except AuthRequiredError:
                    pass  # stored session is dead; sign in properly
                else:
                    return {
                        "status": "already-signed-in",
                        "user_name": existing.user_name,
                        "user_id": existing.user_id,
                        "scopes": list(existing.scopes),
                    }

        pkce = generate_pkce()
        state = new_state()
        listener = LoopbackListener()
        listener.__enter__()
        try:
            redirect_uri = listener.redirect_uri
            url = build_authorize_url(
                self._config.authorize_endpoint,
                client_id=self._config.client_id,
                redirect_uri=redirect_uri,
                scopes=SCOPES,
                state=state,
                pkce=pkce,
                prompt="login" if prompt_login else None,
            )
            # stderr, so it shows up in the MCP log if the browser never opens
            log.info("waiting for Qlik Cloud sign-in in the browser")
            opened = False
            if open_browser:
                try:
                    opened = await asyncio.to_thread(webbrowser.open, url)
                except Exception as exc:  # pragma: no cover - platform dependent
                    log.debug("webbrowser.open failed: %s", exc)
            try:
                params = await asyncio.to_thread(listener.wait_for_callback, timeout)
            except AuthError as exc:
                raise AuthError(f"{exc} Sign-in URL:\n{url}") from exc
        finally:
            listener.close()

        if params.get("error"):
            raise AuthError(
                f"Qlik Cloud refused the sign-in: {params['error']} "
                f"{params.get('error_description', '')}".strip()
            )
        if not state_matches(state, params.get("state")):
            raise AuthError(
                "The sign-in response did not match this request (state mismatch). "
                "Nothing was exchanged. Run qlikcloud_login again."
            )
        code = params.get("code")
        if not code:
            raise AuthError("The sign-in callback carried no authorization code.")

        session, granted = await self._exchange_code(code, pkce.verifier, redirect_uri)
        return {
            "status": "signed-in",
            "user_name": session.user_name,
            "user_id": session.user_id,
            "subject": session.subject,
            "scopes": list(granted),
            "browser_opened": opened,
            "authorize_url": url,
        }

    async def _exchange_code(
        self, code: str, verifier: str, redirect_uri: str
    ) -> tuple[Session, tuple[str, ...]]:
        # One attempt only: a failed exchange consumes the code, so there is
        # nothing to retry and no fallback body encoding worth trying.
        status, body = await self._post_token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": self._config.client_id,
                "code_verifier": verifier,
            }
        )
        if status != 200:
            error, description = _oauth_error(body)
            hint = ""
            if error in ("invalid_request", "invalid_grant") or "redirect" in (description or ""):
                hint = (
                    f"\nThe redirect URI sent was {redirect_uri!r}. The OAuth client must "
                    "have http://localhost/callback registered (scheme, host and path are "
                    "matched exactly; the port is ignored)."
                )
            elif error == "invalid_client":
                hint = (
                    f"\nThis tenant does not recognize client id "
                    f"{self._config.client_id!r}. Check QLIK_OAUTH_CLIENT_ID."
                )
            raise AuthError(
                f"Could not complete sign-in ({status}"
                + (f" {error}" if error else "")
                + f"): {description or 'no detail returned'}.{hint}"
            )

        payload = _json_or_error(body, "token response")
        token = self._store_access_token(payload)
        refresh_token = payload.get("refresh_token")
        granted = tuple(str(payload.get("scope") or " ".join(SCOPES)).split())

        me = await self._fetch_me(token)
        session = Session(
            tenant_url=self._config.tenant_url,
            client_id=self._config.client_id,
            subject=str(me.get("subject") or ""),
            user_id=str(me.get("id") or ""),
            user_name=str(me.get("name") or "unknown"),
            email=me.get("email"),
            refresh_token=refresh_token or "",
            scopes=granted,
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        if refresh_token:
            self._store.save(session)
        else:
            log.warning(
                "no refresh_token was issued; the session will end when the access "
                "token expires"
            )
        self._session = session
        return session, granted

    async def _fetch_me(self, token: _AccessToken) -> dict:
        """Identity comes from the API, never from decoding the access token.

        The token is passed in explicitly: this runs inside sign-in, before the
        session exists, so there is nothing for headers() to load from the store.
        unchecked() sends no auth of its own -- the header has to be built here.
        """
        status, body = await self._request(
            "GET",
            f"{self._config.tenant_url}/api/v1/users/me",
            headers={"Authorization": f"{token.token_type} {token.value}"},
        )
        if status != 200:
            raise AuthError(
                f"Signed in, but reading your user record failed ({status}): "
                f"{body[:200]}"
            )
        return _json_or_error(body, "users/me response")

    # -- sign out -------------------------------------------------------------

    async def logout(self, *, all_accounts: bool = False) -> dict:
        session = self.current_session()
        if session is None and not all_accounts:
            return {"status": "not-signed-in"}

        revoked: bool | None = None
        detail = ""
        if session is not None:
            try:
                revoked, detail = await self._revoke(session)
            except Exception as exc:  # never let logout die before clearing state
                revoked, detail = False, str(exc)

        self._token = None
        self._session = None
        if all_accounts:
            removed = self._store.delete_all(self._config.tenant_url, self._config.client_id)
        else:
            removed = int(
                self._store.delete(
                    session.tenant_url, session.client_id, session.user_id  # type: ignore[union-attr]
                )
            )
        return {
            "status": "signed-out",
            "user_name": session.user_name if session else None,
            "sessions_removed": removed,
            "revoked": revoked,
            "revoke_detail": detail,
        }

    async def _revoke(self, session: Session) -> tuple[bool, str]:
        """Best-effort server-side revocation of this user's token."""
        try:
            headers = await self.headers()
        except (AuthError, AuthRequiredError) as exc:
            return False, f"no usable access token to revoke with ({exc})"

        base = self._config.tenant_url
        status, body = await self._request("GET", f"{base}/api/v1/oauth-tokens", headers=headers)
        if status != 200:
            return False, f"listing tokens returned {status}"
        payload = json.loads(body or "{}")
        items = payload if isinstance(payload, list) else payload.get("data", [])
        mine = [t for t in items if t.get("userId") == session.user_id]
        if not mine:
            return False, "no token for this user was listed"
        failures = []
        for token in mine:
            status, body = await self._request(
                "DELETE", f"{base}/api/v1/oauth-tokens/{token['id']}", headers=headers
            )
            if status not in (200, 202, 204):
                failures.append(f"{token['id'][:8]}: {status}")
        if failures:
            return False, "; ".join(failures)
        return True, f"{len(mine)} token(s) revoked"

    # -- transport ------------------------------------------------------------

    async def _post_token(self, body: dict) -> tuple[int, str]:
        return await self._request("POST", self._config.token_endpoint, json_body=body)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        json_body: Any | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        if self._transport is None:  # pragma: no cover - wiring bug, not user error
            raise AuthError("internal error: no HTTP transport attached to the session")
        merged = {"Accept": "application/json"}
        merged.update(headers or {})
        return await self._transport.unchecked(
            method, url, json_body=json_body, headers=merged
        )


def _json_or_error(body: str, what: str) -> dict:
    try:
        parsed = json.loads(body or "{}")
    except json.JSONDecodeError as exc:
        raise AuthError(f"tenant returned a non-JSON {what}") from exc
    if not isinstance(parsed, dict):
        raise AuthError(f"tenant returned an unexpected {what}")
    return parsed


def _oauth_error(body: str) -> tuple[str | None, str | None]:
    """Pull (error, description) out of an OAuth or Qlik error body."""
    try:
        parsed = json.loads(body or "{}")
    except json.JSONDecodeError:
        return None, (body or "").strip()[:200] or None
    if isinstance(parsed, dict):
        if parsed.get("error"):
            return str(parsed["error"]), _first_str(parsed.get("error_description"))
        errors = parsed.get("errors")
        if isinstance(errors, list) and errors:
            first = errors[0] or {}
            return (
                _first_str(first.get("code")),
                _first_str(first.get("detail")) or _first_str(first.get("title")),
            )
    return None, (body or "").strip()[:200] or None


def _first_str(value) -> str | None:
    if value is None:
        return None
    return str(value)
