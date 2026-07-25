"""Authorization Code + PKCE primitives and the loopback callback listener.

Pure and synchronous: no HTTP client, no session state. Callers run wait_for_code()
in a worker thread. That keeps the crypto-adjacent parts directly unit-testable.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import selectors
import socket
import time
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from ..config import REDIRECT_HOST, REDIRECT_PATH
from ..errors import AuthError

log = logging.getLogger(__name__)

# RFC 7636 allows 43-128 characters. 64 random bytes lands comfortably inside it.
_VERIFIER_BYTES = 64
_STATE_BYTES = 24

_SUCCESS_HTML = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Signed in to Qlik Cloud</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         display: grid; place-items: center; min-height: 100vh; margin: 0; }
  main { text-align: center; padding: 2rem; max-width: 30rem; }
  h1 { font-size: 1.25rem; margin: 0 0 .5rem; }
  p { margin: 0; opacity: .75; }
</style></head>
<body><main>
  <h1>Signed in to Qlik Cloud</h1>
  <p>You can close this tab and go back to your assistant.</p>
</main></body></html>
"""

_FAILURE_HTML = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<title>Sign-in did not complete</title>
<style>
  :root { color-scheme: light dark; }
  body { font: 16px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
         display: grid; place-items: center; min-height: 100vh; margin: 0; }
  main { text-align: center; padding: 2rem; max-width: 30rem; }
  h1 { font-size: 1.25rem; margin: 0 0 .5rem; }
  p { margin: 0; opacity: .75; }
</style></head>
<body><main>
  <h1>Sign-in did not complete</h1>
  <p>Close this tab and run the sign-in tool again.</p>
</main></body></html>
"""


@dataclass(frozen=True)
class Pkce:
    """A verifier and its S256 challenge. Never log either value."""

    verifier: str
    challenge: str
    method: str = "S256"


def generate_pkce() -> Pkce:
    verifier = secrets.token_urlsafe(_VERIFIER_BYTES)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return Pkce(verifier=verifier, challenge=challenge)


def new_state() -> str:
    return secrets.token_urlsafe(_STATE_BYTES)


def state_matches(expected: str, received: str | None) -> bool:
    """Constant-time comparison, so a mismatch leaks nothing by timing."""
    if not received:
        return False
    return hmac.compare_digest(expected, received)


def build_authorize_url(
    authorize_endpoint: str,
    *,
    client_id: str,
    redirect_uri: str,
    scopes: tuple[str, ...],
    state: str,
    pkce: Pkce,
    prompt: str | None = None,
) -> str:
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": " ".join(scopes),
        "state": state,
        "code_challenge": pkce.challenge,
        "code_challenge_method": pkce.method,
    }
    if prompt:
        # OIDC: "login" forces re-authentication instead of silently reusing the
        # browser's existing session. Without it, switching accounts means
        # clearing cookies by hand.
        params["prompt"] = prompt
    return f"{authorize_endpoint}?{urlencode(params)}"


class _Handler(BaseHTTPRequestHandler):
    """Captures one OAuth callback. Anything else gets a 404."""

    protocol_version = "HTTP/1.0"

    def log_message(self, *args) -> None:  # noqa: D102 - silence stderr access log
        pass

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        parsed = urlsplit(self.path)
        if parsed.path.rstrip("/") != REDIRECT_PATH.rstrip("/"):
            # Browsers ask for /favicon.ico and friends; ignore without finishing.
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        params = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        self.server.captured = params  # type: ignore[attr-defined]

        body = _SUCCESS_HTML if params.get("code") else _FAILURE_HTML
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _CallbackServer(HTTPServer):
    captured: dict[str, str] | None = None

    def handle_error(self, request, client_address) -> None:
        # The default implementation prints a traceback to stdout, which would
        # corrupt the MCP stdio channel.
        log.debug("loopback listener error from %s", client_address, exc_info=True)


class LoopbackListener:
    """One-shot HTTP listener on the loopback interface.

    Binds an ephemeral port: the tenant ignores the port when matching a registered
    ``localhost`` redirect URI, so nothing needs configuring and there is no port to
    collide with. Also binds ``::1`` when ``localhost`` resolves there, since the
    browser picks the address, not us.
    """

    def __init__(self) -> None:
        self._servers: list[_CallbackServer] = []
        self.port = 0

    def __enter__(self) -> "LoopbackListener":
        try:
            primary = _CallbackServer(("127.0.0.1", 0), _Handler)
        except OSError as exc:
            raise AuthError(
                f"Could not open a local port to receive the sign-in callback: {exc}. "
                "A sandbox or firewall may be blocking listening sockets."
            ) from exc
        self.port = primary.server_address[1]
        self._servers.append(primary)

        if _localhost_resolves_to_ipv6():
            try:
                secondary = _CallbackServer(("::1", self.port), _Handler)
                secondary.address_family = socket.AF_INET6
                self._servers.append(secondary)
            except OSError:
                log.debug("could not also bind ::1 on port %s", self.port)
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        for server in self._servers:
            try:
                server.server_close()
            except OSError:  # pragma: no cover - best effort
                pass
        self._servers.clear()

    @property
    def redirect_uri(self) -> str:
        return f"http://{REDIRECT_HOST}:{self.port}{REDIRECT_PATH}"

    def wait_for_callback(self, timeout: float) -> dict[str, str]:
        """Block until the browser hits /callback, then stop listening.

        Returns the callback query parameters. Raises AuthError on timeout. Requests
        to other paths are answered and ignored, so a favicon fetch cannot consume
        the one request we care about.
        """
        if not self._servers:
            raise AuthError("the loopback listener is not running")

        deadline = time.monotonic() + timeout
        with selectors.DefaultSelector() as sel:
            for server in self._servers:
                sel.register(server.socket, selectors.EVENT_READ, server)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    self.close()
                    raise AuthError(
                        f"No response from the browser within {int(timeout)} seconds. "
                        "Run the sign-in tool again."
                    )
                for key, _ in sel.select(timeout=min(remaining, 1.0)):
                    server: _CallbackServer = key.data
                    server.handle_request()
                    if server.captured is not None:
                        captured = server.captured
                        self.close()
                        return captured


def _localhost_resolves_to_ipv6() -> bool:
    try:
        infos = socket.getaddrinfo("localhost", None)
    except socket.gaierror:  # pragma: no cover - broken resolver
        return False
    return any(family == socket.AF_INET6 for family, *_ in infos)
