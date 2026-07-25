"""The HTTP client: one pooled connection, explicit retries, typed errors.

Replaces the previous design, which spawned an external CLI process for every API
call and sniffed its stdout for the word "Error", with one keep-alive connection and
real exceptions.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import sys
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from . import USER_AGENT
from .auth import AuthProvider
from .config import Config
from .errors import AuthRequiredError, QlikApiError, TransportError, redact

log = logging.getLogger(__name__)

MAX_RETRIES = 3
_BACKOFF_BASE = 0.5
_BACKOFF_CAP = 8.0
_RETRY_AFTER_CAP = 30.0
_CALL_DEADLINE = 90.0
_MAX_CONCURRENCY = 5
_RETRY_STATUSES = frozenset({500, 502, 503, 504})

# Pagination caps. Every one of them is reported in the result when hit.
DEFAULT_MAX_PAGES = 10
MAX_PAGES_CEILING = 100
MAX_TOTAL_ITEMS = 5000
MAX_MERGED_CHARS = 200_000

# A URL scheme, but only where it would actually redirect the request: at the very
# start of the path. Matching "://" anywhere also rejected Qlik's lineage paths,
# which embed a QRI like qri:app:sense://<appId> mid-path.
_SCHEME_PREFIX = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")

# Endpoints tools must never reach. Not about privilege escalation - the token
# cannot exceed the user either way - but about minting or reading a durable
# credential that would then land in a chat log.
# See specs/005-permission-fidelity.md section 4.
_DENIED = (
    re.compile(r"^api/oauth(/|$)", re.IGNORECASE),
    re.compile(r"^oauth(/|$)", re.IGNORECASE),
    re.compile(r"^api/v1/api-keys(/|\?|$)", re.IGNORECASE),
    re.compile(r"^api/v1/oauth-clients(/|\?|$)", re.IGNORECASE),
    re.compile(r"^api/v1/oauth-tokens(/|\?|$)", re.IGNORECASE),
    re.compile(r"^api/v1/csrf-token(/|\?|$)", re.IGNORECASE),
)

DENY_MESSAGE = (
    "Blocked: {path} is a credential endpoint and is not reachable through this "
    "server's tools. Managing API keys, OAuth clients, or OAuth tokens is done in "
    "the Qlik Cloud Management Console. Sign-out revokes this server's own token "
    "via qlikcloud_logout."
)


@dataclass
class Response:
    status: int
    headers: dict[str, str]
    text: str
    json: Any | None

    @property
    def data(self) -> list:
        """The `data` array of a list response, or [] when shaped differently."""
        if isinstance(self.json, list):
            return self.json
        if isinstance(self.json, dict):
            items = self.json.get("data")
            if isinstance(items, list):
                return items
        return []


class QlikClient:
    def __init__(self, config: Config, auth: AuthProvider) -> None:
        self._config = config
        self._auth = auth
        self._client: httpx.AsyncClient | None = None
        self._client_lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(_MAX_CONCURRENCY)

    # -- lifecycle ------------------------------------------------------------

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client
        async with self._client_lock:
            if self._client is None:  # created lazily, bound to the running loop
                self._client = httpx.AsyncClient(
                    limits=httpx.Limits(max_connections=10, max_keepalive_connections=5),
                    timeout=httpx.Timeout(
                        connect=self._config.connect_timeout,
                        read=self._config.read_timeout,
                        write=self._config.write_timeout,
                        pool=self._config.pool_timeout,
                    ),
                    follow_redirects=True,
                    headers={"Accept": "application/json", "User-Agent": USER_AGENT},
                )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # -- URL building ---------------------------------------------------------

    def build_url(self, path: str) -> str:
        """Turn a caller-supplied path into a URL on the configured tenant.

        Accepts `/api/v1/x`, `api/v1/x`, and the legacy qlik-cli `v1/x`. Rejects
        anything that would point the request somewhere else, and refuses the
        credential endpoints.
        """
        raw = (path or "").strip()
        if not raw:
            raise ValueError("path must not be empty")
        # A scheme only redirects the request when it *starts* the path. "://" can
        # appear legitimately inside a segment: Qlik's lineage endpoints embed a QRI
        # such as .../nodes/qri:app:sense://<appId>/overview, and rejecting those
        # made every lineage path unreachable.
        if raw.startswith("//") or _SCHEME_PREFIX.match(raw):
            raise ValueError(
                f"path must be a tenant-relative path such as /api/v1/spaces, not a full "
                f"URL ({raw[:60]!r}). This server only talks to {self._config.tenant_url}."
            )
        cleaned = raw.lstrip("/")
        if any(segment == ".." for segment in cleaned.split("/")):
            raise ValueError("path must not contain '..' segments")

        normalized = cleaned if cleaned.startswith("api/") else f"api/{cleaned}"
        for pattern in _DENIED:
            if pattern.match(cleaned) or pattern.match(normalized):
                raise PermissionError(DENY_MESSAGE.format(path=f"/{normalized}"))
        return f"{self._config.tenant_url}/{normalized}"

    # -- requests -------------------------------------------------------------

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Any | None = None,
        json_body: Any | None = None,
        headers: dict[str, str] | None = None,
        read_timeout: float | None = None,
    ) -> Response:
        url = self.build_url(path)
        return await self._send(
            method,
            url,
            params=params,
            json_body=json_body,
            extra_headers=headers,
            read_timeout=read_timeout,
            path=_display_path(url, self._config.tenant_url),
        )

    async def get(self, path: str, **kwargs) -> Response:
        return await self.request("GET", path, **kwargs)

    async def post(self, path: str, **kwargs) -> Response:
        return await self.request("POST", path, **kwargs)

    async def put(self, path: str, **kwargs) -> Response:
        return await self.request("PUT", path, **kwargs)

    async def patch(self, path: str, **kwargs) -> Response:
        return await self.request("PATCH", path, **kwargs)

    async def delete(self, path: str, **kwargs) -> Response:
        return await self.request("DELETE", path, **kwargs)

    async def get_absolute(self, url: str) -> Response:
        """Follow a tenant-supplied absolute URL (pagination `links.next`).

        Validated against the configured tenant, so a rogue `next` href cannot
        redirect a credentialed request.
        """
        expected = urlsplit(self._config.tenant_url).netloc.lower()
        actual = urlsplit(url).netloc.lower()
        if actual != expected:
            raise ValueError(
                f"refusing to follow a pagination link to {actual!r}; "
                f"this server only talks to {expected!r}"
            )
        return await self._send(
            "GET", url, path=_display_path(url, self._config.tenant_url)
        )

    async def get_all_pages(
        self,
        path: str,
        *,
        params: Any | None = None,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> dict:
        """Follow `links.next` and merge the pages.

        Caps are reported rather than applied silently: a partial result that looks
        complete is how someone concludes a tenant has 40 apps when it has 400.
        """
        pages = max(1, min(int(max_pages), MAX_PAGES_CEILING))
        response = await self.request("GET", path, params=params)

        items: list = []
        page_count = 0
        truncated_reason: str | None = None
        while True:
            page_count += 1
            items.extend(response.data)
            if len(items) >= MAX_TOTAL_ITEMS:
                truncated_reason = f"reached the {MAX_TOTAL_ITEMS}-item limit"
                break
            if page_count >= pages:
                next_href = _next_href(response.json)
                if next_href:
                    truncated_reason = (
                        f"stopped at max_pages={pages}; more pages are available"
                    )
                break
            next_href = _next_href(response.json)
            if not next_href:
                break
            # A failure here raises: a half-merged list must never be returned as if
            # it were complete.
            response = await self.get_absolute(next_href)

        merged: dict = {
            "data": items,
            "pageCount": page_count,
            "itemCount": len(items),
            "truncated": truncated_reason is not None,
        }
        if truncated_reason:
            merged["truncatedReason"] = truncated_reason

        rendered = json.dumps(merged, ensure_ascii=False)
        if len(rendered) > MAX_MERGED_CHARS:
            keep = _fit_items(items, MAX_MERGED_CHARS)
            merged["data"] = items[:keep]
            merged["itemCount"] = keep
            merged["truncated"] = True
            merged["truncatedReason"] = (
                f"response exceeded {MAX_MERGED_CHARS} characters; "
                f"kept {keep} of {len(items)} item(s)"
            )
        return merged

    async def unchecked(
        self,
        method: str,
        url: str,
        *,
        json_body: Any | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        """Raw request for the auth module only: no auth headers, no deny-list.

        The deny-list guards the *tool* surface; the auth module is the one
        legitimate caller of /oauth/token. Not reachable from any tool.
        """
        client = await self._get_client()
        async with self._semaphore:
            try:
                response = await client.request(
                    method, url, json=json_body, headers=headers
                )
            except httpx.HTTPError as exc:
                raise TransportError(
                    f"could not reach {urlsplit(url).netloc}: {type(exc).__name__}: {exc}"
                ) from exc
        return response.status_code, response.text

    # -- the retrying core ----------------------------------------------------

    async def _send(
        self,
        method: str,
        url: str,
        *,
        params: Any | None = None,
        json_body: Any | None = None,
        extra_headers: dict[str, str] | None = None,
        read_timeout: float | None = None,
        path: str = "",
    ) -> Response:
        method = method.upper()
        client = await self._get_client()
        deadline = time.monotonic() + _CALL_DEADLINE
        refreshed_once = False
        attempt = 0
        started = time.monotonic()

        while True:
            attempt += 1
            headers = dict(await self._auth.headers())
            headers.update(extra_headers or {})
            # A per-request read timeout rides on the Request's extensions, which is
            # what build_request(timeout=...) sets. send() takes no timeout.
            build_kwargs: dict[str, Any] = {}
            if read_timeout is not None:
                build_kwargs["timeout"] = httpx.Timeout(
                    connect=self._config.connect_timeout,
                    read=read_timeout,
                    write=self._config.write_timeout,
                    pool=self._config.pool_timeout,
                )

            sent = False
            try:
                async with self._semaphore:
                    request = client.build_request(
                        method,
                        url,
                        params=params,
                        json=json_body,
                        headers=headers,
                        **build_kwargs,
                    )
                    sent = True
                    response = await client.send(request)
            except httpx.HTTPError as exc:
                # A request that never left the machine is always safe to replay.
                replayable = not sent or isinstance(
                    exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)
                )
                if not replayable and not _is_idempotent(method):
                    raise TransportError(
                        f"{method} {path} failed after the request was sent "
                        f"({type(exc).__name__}: {exc}). Not retried: the operation may "
                        "have been applied. Check the resource before retrying."
                    ) from exc
                if attempt > MAX_RETRIES or not _budget_for(deadline, attempt):
                    raise TransportError(
                        f"could not reach {urlsplit(url).netloc} after {attempt} "
                        f"attempt(s): {type(exc).__name__}: {exc}. "
                        f"Check connectivity and QLIK_TENANT_URL."
                    ) from exc
                await self._sleep_backoff(attempt, None, method, path, str(exc))
                continue

            if response.status_code == 401 and not refreshed_once:
                refreshed_once = True
                log.info("401 on %s %s; refreshing the access token once", method, path)
                await self._auth.invalidate()
                try:
                    await self._auth.headers()
                except AuthRequiredError:
                    raise
                continue

            if self._should_retry(response.status_code, method) and attempt <= MAX_RETRIES:
                retry_after = _parse_retry_after(response.headers.get("retry-after"))
                if _budget_for(deadline, attempt, retry_after):
                    await self._sleep_backoff(
                        attempt, retry_after, method, path, f"status {response.status_code}"
                    )
                    continue

            log.info(
                "%s %s -> %s in %dms (attempt %d)",
                method,
                path,
                response.status_code,
                int((time.monotonic() - started) * 1000),
                attempt,
            )
            if log.isEnabledFor(logging.DEBUG):
                log.debug("response body: %s", redact(response.text[:2000]))

            if response.status_code >= 400:
                raise QlikApiError.from_response(
                    status=response.status_code,
                    headers=dict(response.headers),
                    text=response.text,
                    method=method,
                    path=path,
                    attempts=attempt,
                )
            return _wrap(response)

    def _should_retry(self, status: int, method: str) -> bool:
        if status == 429:
            return True  # rate-limited means it was not applied
        if status in _RETRY_STATUSES:
            # A mutation may already have committed; surface it instead of replaying.
            return method == "GET"
        return False

    async def _sleep_backoff(
        self,
        attempt: int,
        retry_after: float | None,
        method: str,
        path: str,
        reason: str,
    ) -> None:
        if retry_after is not None:
            delay = min(retry_after, _RETRY_AFTER_CAP)
        else:
            delay = random.uniform(0, min(_BACKOFF_CAP, _BACKOFF_BASE * (2**attempt)))
        log.info(
            "retrying %s %s in %.2fs (attempt %d, %s)", method, path, delay, attempt, reason
        )
        await asyncio.sleep(delay)


def _wrap(response: httpx.Response) -> Response:
    parsed: Any | None = None
    if response.content:
        try:
            parsed = response.json()
        except (json.JSONDecodeError, ValueError):
            parsed = None
    return Response(
        status=response.status_code,
        headers=dict(response.headers),
        text=response.text,
        json=parsed,
    )


def _is_idempotent(method: str) -> bool:
    return method in ("GET", "HEAD", "OPTIONS")


def _budget_for(deadline: float, attempt: int, retry_after: float | None = None) -> bool:
    """Is there time left for another attempt plus its wait?"""
    wait = min(retry_after, _RETRY_AFTER_CAP) if retry_after is not None else (
        min(_BACKOFF_CAP, _BACKOFF_BASE * (2**attempt))
    )
    return time.monotonic() + wait < deadline


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    import datetime as _dt

    now = _dt.datetime.now(_dt.timezone.utc)
    if when.tzinfo is None:
        when = when.replace(tzinfo=_dt.timezone.utc)
    return max(0.0, (when - now).total_seconds())


def _next_href(payload: Any) -> str | None:
    """The `links.next.href` of a Qlik list response, if there is one.

    Absent on non-paginated shapes, which is treated as "single page" rather than an
    error — not every collection endpoint uses this envelope.
    """
    if not isinstance(payload, dict):
        return None
    links = payload.get("links")
    if not isinstance(links, dict):
        return None
    nxt = links.get("next")
    if isinstance(nxt, dict):
        href = nxt.get("href")
        return str(href) if href else None
    if isinstance(nxt, str) and nxt:
        return nxt
    return None


def _fit_items(items: list, budget: int) -> int:
    """How many items fit in `budget` characters once serialized."""
    used = 0
    for index, item in enumerate(items):
        used += len(json.dumps(item, ensure_ascii=False)) + 1
        if used > budget:
            return index
    return len(items)


def _display_path(url: str, tenant_url: str) -> str:
    """The tenant-relative path, for logs and error messages."""
    if url.startswith(tenant_url):
        return url[len(tenant_url) :] or "/"
    parts = urlsplit(url)
    return parts.path or "/"


def configure_logging(level: str) -> None:
    """Log to stderr only.

    stdout is the MCP stdio JSON-RPC channel: anything written there corrupts the
    protocol and the connector dies without a useful message.
    """
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("qlik_admin_mcp")
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.propagate = False
