"""Governance-aware delete: retire to the Recycle Bin, never hard-delete.

The rules and their wording are carried over from v0.2.0 unchanged. What changes is
that they now run with the signed-in user's rights, so a user can only retire what
they are allowed to move. That is the intended behaviour, not a regression: see
specs/005-permission-fidelity.md section 6.
"""

from __future__ import annotations

import logging
from typing import Callable

from mcp.server.fastmcp import FastMCP

from ..client import QlikClient
from ..errors import QlikApiError, QlikError, format_error

log = logging.getLogger(__name__)

RECYCLE_BIN_NAME = "Recycle Bin"


def register(
    mcp: FastMCP,
    *,
    client: QlikClient | None,
    guard: Callable[[], str | None],
) -> None:
    @mcp.tool()
    async def qlikcloud_delete(path: str) -> str:
        """Delete a Qlik Cloud resource, with governance rules enforced.

        Runs as the signed-in Qlik Cloud user, with exactly their permissions: you can
        only retire resources you are allowed to move, and you must be able to see the
        Recycle Bin space. Retiring someone else's app is an admin action, performed by
        an admin being the one signed in.

        Supported resources and their governance behaviour:
        - Apps (/api/v1/apps/...): moved to the Recycle Bin shared space, never hard-deleted.
        - Automations (/api/v1/automations/...): moved to the Recycle Bin shared space.
        - Data files (/api/v1/data-files/...): moved to the Recycle Bin shared space.
        - Spaces (/api/v1/spaces/...): blocked. Must be deleted manually in the
          Qlik Cloud Management Console.
        - All other resource types: not supported by this tool.

        Nothing can be deleted permanently through this server. Anything already in
        the Recycle Bin is refused outright — for every user, tenant admins included.
        Emptying the Recycle Bin is done by hand in the Qlik Cloud Activity Center in
        the hub. Do not look for another route: there is none, and offering one would
        be wrong.

        IMPORTANT: Before calling this tool, tell the user exactly what will be
        deleted and wait for explicit confirmation.

        Args:
            path: API path, e.g. /api/v1/automations/abc123
        """
        if (blocked := guard()) is not None:
            return blocked
        assert client is not None

        normalized = _normalize(path)

        # --- Spaces: blocked ---
        if normalized.startswith("v1/spaces"):
            return (
                "Blocked: space deletion is not permitted through this tool. "
                "Spaces must be deleted manually in the Qlik Cloud Management Console."
            )

        resource_type, resource_id = detect_recycle_bin_resource(normalized)
        if resource_type:
            name = await _resolve_name(client, resource_id, resource_type)
            try:
                space_id = await _find_recycle_bin(client)
            except _RecycleBinMissing as exc:
                return str(exc)
            except QlikError as exc:
                return format_error(exc)

            # Nothing already retired may be touched again. Without this the call
            # would "move" the resource to the space it is already in and report
            # success, which reads as if something had been deleted.
            if await _is_in_recycle_bin(client, resource_type, resource_id, space_id):
                return (
                    f"Blocked: '{name}' ({resource_id}) is already in "
                    f"'{RECYCLE_BIN_NAME}'. Nothing in the Recycle Bin can be deleted "
                    "through this server — not by any user, and not by tenant admins "
                    "either. Permanent deletion is done by hand in the Qlik Cloud "
                    "Activity Center in the hub. Nothing was changed."
                )

            try:
                await _move_to_recycle_bin(client, resource_type, resource_id, space_id)
            except QlikError as exc:
                return format_error(exc)
            return (
                f"'{name}' ({resource_id}) has been moved to '{RECYCLE_BIN_NAME}'. "
                "It is no longer visible to end users but has not been hard-deleted."
            )

        # --- Everything else: not supported ---
        return (
            "Blocked: this resource type is not supported by this tool. "
            "Supported: apps (recycle bin), automations, and data files."
        )


class _RecycleBinMissing(QlikError):
    """The Recycle Bin space is absent, or invisible to this user."""


def _normalize(path: str) -> str:
    """Reduce either path form to the `v1/...` shape the matcher expects."""
    cleaned = (path or "").strip().lstrip("/")
    if cleaned.startswith("api/"):
        cleaned = cleaned[len("api/") :]
    return cleaned


def detect_recycle_bin_resource(path: str) -> tuple[str, str] | tuple[None, None]:
    """Return (resource_type, resource_id) for paths that use the recycle bin flow.

    Accepts both `v1/apps/{id}` and `/api/v1/apps/{id}`.
    """
    normalized = _normalize(path)
    segments = normalized.split("/")
    if normalized.startswith("v1/apps/") and len(segments) > 2 and segments[2]:
        return "app", segments[2]
    if normalized.startswith("v1/automations/") and len(segments) > 2 and segments[2]:
        return "automation", segments[2]
    if normalized.startswith("v1/data-files/") and len(segments) > 2 and segments[2]:
        return "datafile", segments[2]
    return None, None


async def _resolve_name(client: QlikClient, resource_id: str, resource_type: str) -> str:
    """Best-effort human-readable name. Falls back to the id.

    A failure here is not fatal — the caller only wants a nicer message.
    """
    try:
        response = await client.get(
            "/api/v1/items",
            params=[("resourceId", resource_id), ("resourceType", resource_type)],
        )
    except QlikError as exc:
        log.debug("name lookup failed for %s: %s", resource_id, exc)
        return resource_id
    items = response.data
    if items and isinstance(items[0], dict):
        return str(items[0].get("name") or resource_id)
    return resource_id


async def _is_in_recycle_bin(
    client: QlikClient, resource_type: str, resource_id: str, bin_space_id: str
) -> bool:
    """Is this resource already retired?

    Apps are asked directly, because an app in a personal space does not appear in
    `/api/v1/items` at all. A lookup failure returns False: refusing a legitimate
    retire because of a failed probe would be worse than the duplicate move this
    check exists to prevent, and the move itself is idempotent.
    """
    try:
        if resource_type == "app":
            response = await client.get(f"/api/v1/apps/{resource_id}")
            attributes = (response.json or {}).get("attributes") or {}
            return str(attributes.get("spaceId") or "") == bin_space_id

        response = await client.get(
            "/api/v1/items",
            params=[("resourceId", resource_id), ("resourceType", resource_type)],
        )
        items = response.data
        if items and isinstance(items[0], dict):
            return str(items[0].get("spaceId") or "") == bin_space_id
    except QlikError as exc:
        log.debug("recycle-bin membership check failed for %s: %s", resource_id, exc)
    return False


async def _find_recycle_bin(client: QlikClient) -> str:
    """Return the Recycle Bin space id, or raise _RecycleBinMissing."""
    response = await client.get("/api/v1/spaces", params={"name": RECYCLE_BIN_NAME})
    # The API matches loosely; require an exact name.
    matches = [s for s in response.data if s.get("name") == RECYCLE_BIN_NAME]
    if not matches:
        raise _RecycleBinMissing(
            f"Recycle bin unavailable: no shared space named '{RECYCLE_BIN_NAME}' "
            "is visible to you in this tenant. That space must be created by an "
            "admin, and you must have access to it, before resources can be retired. "
            "Nothing was moved or deleted."
        )
    return str(matches[0]["id"])


async def _move_to_recycle_bin(
    client: QlikClient, resource_type: str, resource_id: str, space_id: str
) -> None:
    if resource_type == "app":
        await client.put(f"/api/v1/apps/{resource_id}/space", json_body={"spaceId": space_id})
        return
    if resource_type == "automation":
        await client.post(
            f"/api/v1/automations/{resource_id}/actions/change-space",
            json_body={"spaceId": space_id},
        )
        return
    if resource_type == "datafile":
        response = await client.post(
            "/api/v1/data-files/actions/change-space",
            json_body={"change-space": [{"id": resource_id, "spaceId": space_id}]},
        )
        # 207 Multi-Status: the outer response is a success even when the item failed.
        for item in response.data:
            if not isinstance(item, dict):
                continue
            status = item.get("status", 200)
            try:
                status = int(status)
            except (TypeError, ValueError):
                status = 200
            if status >= 400:
                detail = item.get("detail") or item.get("title") or "unknown error"
                raise QlikApiError(
                    status,
                    title="Data file move failed",
                    detail=str(detail),
                    method="POST",
                    path="/api/v1/data-files/actions/change-space",
                )
        return
    raise QlikError(f"unsupported resource type '{resource_type}' for recycle bin move.")
