"""Environment configuration.

The only module that reads os.environ. Nothing here is a secret: the OAuth client
is public, so a tenant URL and a client id are all a user needs.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from urllib.parse import urlsplit

from .errors import ConfigError

# Requested scopes are a constant, not configuration. An admin scope must never be
# requestable, by anyone, for any reason. See specs/005-permission-fidelity.md.
SCOPES: tuple[str, ...] = ("user_default", "offline_access")

# The tenant exact-matches scheme, host, and path of the redirect URI and ignores
# the port (verified, specs/000-overview.md section 9), so these are constants and
# the port is chosen at runtime.
REDIRECT_HOST = "localhost"
REDIRECT_PATH = "/callback"

# Generous read timeout: data-governance reads and app-script writes are slow.
DEFAULT_CONNECT_TIMEOUT = 10.0
DEFAULT_READ_TIMEOUT = 60.0
DEFAULT_WRITE_TIMEOUT = 30.0
DEFAULT_POOL_TIMEOUT = 5.0

_IGNORED_VARS = ("QLIK_API_KEY", "QLIK_OAUTH_CLIENT_SECRET")


@dataclass(frozen=True)
class Config:
    tenant_url: str
    client_id: str
    log_level: str = "INFO"
    connect_timeout: float = DEFAULT_CONNECT_TIMEOUT
    read_timeout: float = DEFAULT_READ_TIMEOUT
    write_timeout: float = DEFAULT_WRITE_TIMEOUT
    pool_timeout: float = DEFAULT_POOL_TIMEOUT

    @property
    def token_endpoint(self) -> str:
        return f"{self.tenant_url}/oauth/token"

    @property
    def authorize_endpoint(self) -> str:
        return f"{self.tenant_url}/oauth/authorize"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "Config":
        """Build a Config, reporting every problem at once.

        A user fixing three variables should learn that in one round trip, not
        three.
        """
        src = os.environ if env is None else env
        tenant_raw = (src.get("QLIK_TENANT_URL") or "").strip()
        client_id = (src.get("QLIK_OAUTH_CLIENT_ID") or "").strip()

        problems: list[str] = []
        tenant_url = ""
        if not tenant_raw:
            problems.append("QLIK_TENANT_URL is not set (e.g. https://your-tenant.eu.qlikcloud.com)")
        else:
            try:
                tenant_url = normalize_tenant_url(tenant_raw)
            except ConfigError as exc:
                problems.append(f"QLIK_TENANT_URL: {exc}")
        if not client_id:
            problems.append(
                "QLIK_OAUTH_CLIENT_ID is not set (the public client id from your Qlik admin)"
            )

        if problems:
            raise ConfigError(
                "Configuration is incomplete:\n  - "
                + "\n  - ".join(problems)
                + "\nSee .env.example. Neither value is a secret."
            )

        return cls(
            tenant_url=tenant_url,
            client_id=client_id,
            log_level=(src.get("QLIK_LOG_LEVEL") or "INFO").strip().upper(),
            connect_timeout=_float_env(src, "QLIK_HTTP_CONNECT_TIMEOUT", DEFAULT_CONNECT_TIMEOUT),
            read_timeout=_float_env(src, "QLIK_HTTP_READ_TIMEOUT", DEFAULT_READ_TIMEOUT),
            write_timeout=_float_env(src, "QLIK_HTTP_WRITE_TIMEOUT", DEFAULT_WRITE_TIMEOUT),
            pool_timeout=_float_env(src, "QLIK_HTTP_POOL_TIMEOUT", DEFAULT_POOL_TIMEOUT),
        )


def ignored_credential_vars(env: dict[str, str] | None = None) -> list[str]:
    """Credential env vars from v0.2.x that this version deliberately ignores."""
    src = os.environ if env is None else env
    return [name for name in _IGNORED_VARS if (src.get(name) or "").strip()]


def _float_env(src, name: str, default: float) -> float:
    raw = (src.get(name) or "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number of seconds, got {raw!r}") from exc
    if value <= 0:
        raise ConfigError(f"{name} must be greater than zero, got {raw!r}")
    return value


def normalize_tenant_url(raw: str) -> str:
    """Return ``https://host`` for a tenant URL written any reasonable way.

    Accepts a bare hostname, tolerates a trailing slash and an ``/api`` suffix,
    and refuses anything that would send credentials somewhere unintended.
    """
    value = (raw or "").strip()
    if not value:
        raise ConfigError("must not be empty")

    if "://" not in value:
        value = "https://" + value

    parts = urlsplit(value)
    if parts.scheme != "https":
        raise ConfigError(
            f"must use https, got {parts.scheme!r} — credentials would be sent in the clear"
        )
    if "@" in parts.netloc:
        raise ConfigError("must not contain credentials (user:pass@host)")
    if parts.query or parts.fragment:
        raise ConfigError("must not contain a query string or fragment")
    if not parts.hostname:
        raise ConfigError("does not contain a hostname")

    path = parts.path.rstrip("/")
    if path and path != "/api" and not path.startswith("/api/"):
        raise ConfigError(
            f"unexpected path {parts.path!r} — use just the tenant, "
            "e.g. https://your-tenant.eu.qlikcloud.com"
        )

    return f"https://{parts.netloc}"
