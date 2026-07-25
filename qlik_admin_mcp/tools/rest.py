"""The generic REST read tool.

Only GET is exposed. The write verbs were removed in v0.4.0: a model holding a
general-purpose POST/PUT/PATCH against a whole tenant is a large blast radius for
very little gain, and every write worth making is worth a purpose-built tool that
can state what it is about to change. The client still has post/put/patch — the
governed Recycle Bin move needs them — but nothing reaches them from a prompt
without passing through a tool that governs the operation.

Cutting them also shrinks the advertised tool surface, which is what lets a client
present this server's tools without deferring their schemas behind a search.
"""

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

