"""Error types, response-error parsing, and secret redaction.

Errors are typed rather than string-sniffed. The old code branched on
``raw.startswith("Error")``, which meant a successful payload beginning with the
word "Error" was reported as a failure. Success is decided by HTTP status here,
and nothing else.
"""

from __future__ import annotations

import json
import re
from typing import Iterable

_MAX_DETAIL_CHARS = 2000
_MAX_TEXT_CHARS = 100_000

# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------


class QlikError(Exception):
    """Base for everything this server raises deliberately."""

    def __str__(self) -> str:  # pragma: no cover - trivial
        return redact(super().__str__())


class ConfigError(QlikError):
    """Missing or invalid environment configuration."""


class AuthError(QlikError):
    """Sign-in, token exchange, or refresh failed."""


class AuthRequiredError(AuthError):
    """No usable session: the user has to sign in."""

    def __init__(self, message: str | None = None) -> None:
        super().__init__(
            message
            or "Not signed in. Run qlikcloud_login to authorize this server as "
            "your Qlik Cloud account."
        )


class TransportError(QlikError):
    """Network, DNS, TLS, or timeout failure, after any retries."""


class QlikApiError(QlikError):
    """A 4xx or 5xx from the Qlik Cloud API."""

    def __init__(
        self,
        status: int,
        *,
        code: str | None = None,
        title: str | None = None,
        detail: str | None = None,
        request_id: str | None = None,
        method: str = "",
        path: str = "",
        attempts: int = 1,
    ) -> None:
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.request_id = request_id
        self.method = method
        self.path = path
        self.attempts = attempts
        super().__init__(f"{status} on {method} {path}: {title or ''} {detail or ''}".strip())

    @classmethod
    def from_response(
        cls,
        *,
        status: int,
        headers: dict[str, str],
        text: str,
        method: str,
        path: str,
        attempts: int = 1,
    ) -> "QlikApiError":
        code = title = detail = None
        parsed: object | None = None
        try:
            parsed = json.loads(text or "")
        except (json.JSONDecodeError, ValueError):
            parsed = None

        if isinstance(parsed, dict):
            errors = parsed.get("errors")
            if isinstance(errors, list) and errors:
                first = errors[0] if isinstance(errors[0], dict) else {}
                code = _as_str(first.get("code"))
                title = _as_str(first.get("title"))
                detail = _as_str(first.get("detail"))
                if len(errors) > 1:
                    detail = f"{detail or ''} (+{len(errors) - 1} more)".strip()
            elif parsed.get("error"):
                # OAuth-style body
                code = _as_str(parsed.get("error"))
                title = _as_str(parsed.get("error"))
                detail = _as_str(parsed.get("error_description"))
            elif parsed.get("message"):
                detail = _as_str(parsed.get("message"))

        if not detail and not title:
            detail = (text or "").strip()[:_MAX_DETAIL_CHARS] or None
        elif detail:
            detail = detail[:_MAX_DETAIL_CHARS]

        lowered = {k.lower(): v for k, v in (headers or {}).items()}
        request_id = lowered.get("qlik-request-id") or lowered.get("x-request-id")

        return cls(
            status,
            code=code,
            title=title,
            detail=detail,
            request_id=request_id,
            method=method,
            path=path,
            attempts=attempts,
        )


# ---------------------------------------------------------------------------
# Redaction
# ---------------------------------------------------------------------------

# Values registered here are masked wherever they appear, in any log line, error
# message, or tool result. Tokens register themselves as soon as they are minted,
# so no call site has to remember to pass them in.
_SECRETS: set[str] = set()

_MIN_SECRET_LEN = 8

_SENSITIVE_KEYS = (
    "access_token",
    "refresh_token",
    "code_verifier",
    "code_challenge",
    "client_secret",
    "api_key",
    "apikey",
    "password",
    "authorization",
)

# "access_token": "value"  /  access_token=value
_JSON_PAIR = re.compile(
    r'("(?:' + "|".join(_SENSITIVE_KEYS) + r')"\s*:\s*)"[^"]*"',
    re.IGNORECASE,
)
_QUERY_PAIR = re.compile(
    r"\b(" + "|".join(_SENSITIVE_KEYS + ("code", "state")) + r")=([^&\s\"']+)",
    re.IGNORECASE,
)
_AUTH_HEADER = re.compile(r"(authorization\s*[:=]\s*)(\S+\s+)?\S+", re.IGNORECASE)
# Query strings on the auth endpoints carry the code and state.
_AUTH_URL = re.compile(r"(/oauth/(?:authorize|token)|/callback)\?\S*", re.IGNORECASE)


def register_secret(value: str | None) -> None:
    """Mask ``value`` in all future redact() calls."""
    if value and len(value) >= _MIN_SECRET_LEN:
        _SECRETS.add(value)


def forget_secret(value: str | None) -> None:
    """Stop tracking a value that is no longer live (e.g. a rotated token)."""
    if value:
        _SECRETS.discard(value)


def redact(text: str, *, secrets: Iterable[str] = ()) -> str:
    """Mask credentials in ``text``.

    Applied to every log line, every QlikError message, and every string a tool
    returns. Cheap enough to use unconditionally.
    """
    if not text:
        return text
    out = text
    for value in (*secrets, *_SECRETS):
        if value and len(value) >= _MIN_SECRET_LEN:
            out = out.replace(value, "***")
    out = _AUTH_URL.sub(r"\1?<redacted>", out)
    out = _AUTH_HEADER.sub(lambda m: f"{m.group(1)}{m.group(2) or ''}***", out)
    out = _JSON_PAIR.sub(r'\1"***"', out)
    out = _QUERY_PAIR.sub(r"\1=***", out)
    return out


# ---------------------------------------------------------------------------
# Presenting errors to the user
# ---------------------------------------------------------------------------

_PERMISSION_NEXT = (
    "Qlik denied this: your account does not have permission. This server acts "
    "with your own permissions and cannot elevate them."
)

_NOT_FOUND_NEXT = (
    "Not found — either the path is wrong (paths look like /api/v1/spaces, see "
    "https://qlik.dev/apis/rest/) or your account cannot see this resource. Qlik "
    "returns 404 instead of 403 for some resources you lack access to."
)


def _next_step(exc: QlikApiError) -> str:
    if exc.status == 400:
        return (
            "Check the request body against https://qlik.dev/apis/rest/ for this "
            "endpoint."
        )
    if exc.status == 401:
        return "Your session is no longer valid. Run qlikcloud_login to sign in again."
    if exc.status == 403:
        return _PERMISSION_NEXT
    if exc.status == 404:
        return _NOT_FOUND_NEXT
    if exc.status == 405:
        return "This endpoint does not support that HTTP method."
    if exc.status == 409:
        return "The resource already exists or is in a conflicting state."
    if exc.status == 429:
        return (
            f"Rate limited by the tenant after {exc.attempts} attempt(s). "
            "Retry in a moment."
        )
    if exc.status >= 500:
        return (
            f"The tenant returned a server error after {exc.attempts} attempt(s). "
            "This is usually transient."
        )
    return "See https://qlik.dev/apis/rest/ for this endpoint."


def format_error(exc: Exception) -> str:
    """Render an exception as the text a tool returns.

    Never a traceback, never a secret, and for 403/404 never a suggested
    workaround — there is nothing to elevate to, and hinting otherwise invites a
    model to go looking.
    """
    if isinstance(exc, QlikApiError):
        lines = [f"Error {exc.status} on {exc.method} {exc.path}"]
        summary = ": ".join(p for p in (exc.title, exc.detail) if p)
        if summary:
            lines.append(summary)
        lines.append(f"Next: {_next_step(exc)}")
        if exc.request_id:
            lines.append(f"[request id: {exc.request_id}]")
        return redact("\n".join(lines))
    if isinstance(exc, (AuthError, ConfigError, TransportError, QlikError)):
        return redact(str(exc))
    if isinstance(exc, PermissionError):  # credential deny-list
        return redact(str(exc))
    if isinstance(exc, ValueError):  # bad path or body
        return redact(f"Error: {exc}")
    return redact(f"Error: {type(exc).__name__}: {exc}")


def format_success(status: int, text: str, parsed: object | None) -> str:
    """Render a successful response.

    Success is decided by HTTP status alone. A payload whose text happens to begin
    with "Error" is returned unchanged — the regression this replaces.
    """
    if status == 204 or not (text or "").strip():
        return "(no content)"
    if parsed is not None:
        return json.dumps(parsed, indent=2, ensure_ascii=False)
    if len(text) > _MAX_TEXT_CHARS:
        return f"{text[:_MAX_TEXT_CHARS]}… [truncated, {len(text)} chars total]"
    return text


def _as_str(value) -> str | None:
    if value is None:
        return None
    return str(value)
