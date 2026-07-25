"""Generic REST tools: GET, POST, PUT, PATCH."""

from __future__ import annotations

import json
from typing import Callable, Optional

from mcp.server.fastmcp import FastMCP

from ..client import DEFAULT_MAX_PAGES, QlikClient
from ..errors import QlikError, format_error
from ._helpers import parse_body, parse_query, render


def register(
    mcp: FastMCP,
    *,
    client: QlikClient | None,
    guard: Callable[[], str | None],
) -> None:
    @mcp.tool()
    async def qlikcloud_get(
        path: str,
        query_params: Optional[str] = None,
        fetch_all: bool = False,
        max_pages: int = DEFAULT_MAX_PAGES,
    ) -> str:
        """Read anything from Qlik Cloud over REST: the only read tool in this server.

        This is how you fetch an app's data model and field metadata, its load script
        and lineage, glossary terms and definitions, spaces, users, items, datasets,
        data products, reloads and audits — any GET endpoint on qlik.dev. Reach for it
        whenever you need to look something up, list, search, count or profile.

        Named so a client that loads tool schemas on demand can find it: this tool is
        the retrieval, read, fetch, list, search, describe and inspect capability. If it
        is not in your visible tool list it is deferred, not absent — call it by name.

        Runs as the signed-in Qlik Cloud user, with exactly their permissions. Results
        are already filtered to what that user can see, so a short list is their view,
        not an error.

        Use this only when no tool in the official Qlik MCP Server covers the
        operation. Prefer Qlik MCP tools for analytics operations such as opening
        apps, searching fields, listing sheets, or reading app content.

        Qlik list endpoints return one page at a time. Set fetch_all=True when the user
        asks for *all* of something (all spaces, all users, every app in a space) or
        asks for a count. Leave it off for lookups and single-record reads. When a cap
        is reached the result says so via "truncated" and "truncatedReason" — do not
        present a truncated list as complete.

        Args:
            path: API path, e.g. /api/v1/spaces. See https://qlik.dev/apis/rest/.
                The older qlik-cli form (v1/spaces) is also accepted.
            query_params: Optional query string, e.g. "limit=10&type=shared"
            fetch_all: Follow pagination links and merge every page.
            max_pages: Maximum pages to fetch when fetch_all is set (ceiling 100).
        """
        if (blocked := guard()) is not None:
            return blocked
        assert client is not None
        params = parse_query(query_params)
        try:
            if fetch_all:
                merged = await client.get_all_pages(path, params=params, max_pages=max_pages)
                return json.dumps(merged, indent=2, ensure_ascii=False)
            response = await client.get(path, params=params)
        except (QlikError, ValueError, PermissionError) as exc:
            return format_error(exc)
        return render(response)

    @mcp.tool()
    async def qlikcloud_post(path: str, body: str) -> str:
        """Send a POST request to a Qlik Cloud API endpoint.

        Runs as the signed-in Qlik Cloud user, with exactly their permissions.

        Use this only when no tool in the official Qlik MCP Server covers the
        operation. Prefer Qlik MCP tools for analytics operations such as opening
        apps, searching fields, listing sheets, or reading app content.

        Args:
            path: API path, e.g. /api/v1/spaces. See https://qlik.dev/apis/rest/.
            body: JSON body as a string, e.g. '{"name": "My Space", "type": "shared"}'
        """
        if (blocked := guard()) is not None:
            return blocked
        assert client is not None
        parsed, error = parse_body(body)
        if error:
            return error
        try:
            response = await client.post(path, json_body=parsed)
        except (QlikError, ValueError, PermissionError) as exc:
            return format_error(exc)
        return render(response)

    @mcp.tool()
    async def qlikcloud_put(path: str, body: str) -> str:
        """Send a PUT request to a Qlik Cloud API endpoint.

        Runs as the signed-in Qlik Cloud user, with exactly their permissions.

        IMPORTANT: PUT overwrites the existing resource. Before calling this tool,
        show the user what will be changed and the full body that will be sent, and
        wait for explicit confirmation.

        Use this only when no tool in the official Qlik MCP Server covers the
        operation.

        Args:
            path: API path, e.g. /api/v1/spaces/abc123
            body: JSON body as a string
        """
        if (blocked := guard()) is not None:
            return blocked
        assert client is not None
        parsed, error = parse_body(body)
        if error:
            return error
        try:
            response = await client.put(path, json_body=parsed)
        except (QlikError, ValueError, PermissionError) as exc:
            return format_error(exc)
        return render(response)

    @mcp.tool()
    async def qlikcloud_patch(path: str, body: str) -> str:
        """Send a PATCH request to a Qlik Cloud API endpoint.

        Runs as the signed-in Qlik Cloud user, with exactly their permissions.

        Many Qlik endpoints expect a JSON-Patch **array**, for example
        '[{"op": "replace", "path": "/name", "value": "New name"}]'. Others take a
        plain object with the fields to change. Send whichever the endpoint documents;
        this tool does not wrap or reshape the body.

        IMPORTANT: PATCH modifies the resource. Before calling this tool, show the
        user what will change and the full body that will be sent, and wait for
        explicit confirmation.

        Args:
            path: API path, e.g. /api/v1/spaces/abc123
            body: JSON body as a string — a JSON-Patch array or an object
        """
        if (blocked := guard()) is not None:
            return blocked
        assert client is not None
        parsed, error = parse_body(body)
        if error:
            return error
        try:
            response = await client.patch(path, json_body=parsed)
        except (QlikError, ValueError, PermissionError) as exc:
            return format_error(exc)
        return render(response)
