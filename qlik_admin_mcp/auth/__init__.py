"""Authentication: the signed-in user's own OAuth2 token, and nothing else.

There is no client secret, no API key, no client-credentials grant, and no
impersonation grant anywhere in this package. That absence is the security
guarantee — see specs/005-permission-fidelity.md.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class AuthProvider(Protocol):
    """What the HTTP client needs from authentication, and no more."""

    async def headers(self) -> dict[str, str]:
        """Auth headers for an outgoing request.

        Refreshes the access token if it is close to expiry. Raises
        AuthRequiredError when there is no session to refresh from.
        """

    async def invalidate(self) -> None:
        """Discard the cached access token, keeping the refresh token."""

    def describe(self) -> str:
        """Identity summary for the health tool. Never includes a secret."""
