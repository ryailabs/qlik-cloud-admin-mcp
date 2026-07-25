"""Small shared helpers for the tool modules."""

from __future__ import annotations

import json
from typing import Any

from ..client import Response
from ..errors import format_success

PATH_HELP = (
    "path is a Qlik Cloud REST path such as /api/v1/spaces. See "
    "https://qlik.dev/apis/rest/ for the full API reference. The older qlik-cli form "
    "(v1/spaces) is also accepted."
)

PREFER_OFFICIAL = (
    "Use this only when no tool in the official Qlik MCP Server covers the operation. "
    "Prefer Qlik MCP tools for analytics operations such as opening apps, searching "
    "fields, listing sheets, or reading app content."
)


def parse_body(body: str) -> tuple[Any, str | None]:
    """Parse a JSON body string, returning (parsed, error_message)."""
    try:
        return json.loads(body), None
    except json.JSONDecodeError as exc:
        return None, f"Error: body is not valid JSON: {exc}"


def parse_query(query_params: str | None) -> list[tuple[str, str]] | None:
    """Turn "limit=10&type=shared" into params httpx can encode properly."""
    if not query_params:
        return None
    pairs: list[tuple[str, str]] = []
    for chunk in query_params.split("&"):
        chunk = chunk.strip()
        if not chunk:
            continue
        key, _, value = chunk.partition("=")
        pairs.append((key.strip(), value.strip()))
    return pairs or None


def render(response: Response) -> str:
    return format_success(response.status, response.text, response.json)
