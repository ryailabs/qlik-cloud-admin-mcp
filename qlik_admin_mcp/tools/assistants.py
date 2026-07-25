"""Qlik Answers assistant chat."""

from __future__ import annotations

from typing import Callable, Optional

from mcp.server.fastmcp import FastMCP

from ..client import QlikClient
from ..errors import QlikError, format_error

# Assistant interactions are slow: an LLM round trip happens tenant-side.
INTERACTION_READ_TIMEOUT = 120.0


def register(
    mcp: FastMCP,
    *,
    client: QlikClient | None,
    guard: Callable[[], str | None],
) -> None:
    @mcp.tool()
    async def qlikcloud_assistant_chat(
        assistant_id: str,
        message: str,
        thread_id: Optional[str] = None,
    ) -> str:
        """Send a message to a Qlik Answers assistant and get a response.

        Runs as the signed-in Qlik Cloud user, with exactly their permissions: the
        assistant answers from the knowledge bases that user can access.

        Maintains conversation context across calls by reusing the same thread. On the
        first call, omit thread_id and a new thread is created automatically. Pass the
        returned thread_id on subsequent calls to continue the conversation.

        Args:
            assistant_id: ID of the assistant to query (use qlikcloud_get with path
                /api/v1/assistants to list them)
            message: The question or message to send
            thread_id: Optional thread ID from a previous call to continue the
                conversation
        """
        if (blocked := guard()) is not None:
            return blocked
        assert client is not None

        try:
            if not thread_id:
                created = await client.post(
                    f"/api/v1/assistants/{assistant_id}/threads", json_body={}
                )
                record = created.json if isinstance(created.json, dict) else {}
                thread_id = record.get("id")
                if not thread_id:
                    return f"Error: could not create thread: {created.text[:500]}"

            response = await client.post(
                f"/api/v1/assistants/{assistant_id}/threads/{thread_id}/interactions",
                json_body={"prompt": message},
                read_timeout=INTERACTION_READ_TIMEOUT,
            )
        except (QlikError, ValueError, PermissionError) as exc:
            return format_error(exc)

        payload = response.json if isinstance(response.json, dict) else {}
        content = (payload.get("response") or {}).get("content", "")
        if not content:
            return f"Error: no response content in: {response.text[:500]}"
        return f"[thread_id: {thread_id}]\n\n{content}"
