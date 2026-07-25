"""Access-token cache, refresh, rotation, and the sign-in exchange."""

from __future__ import annotations

import asyncio
import json
import logging

import pytest

from qlik_admin_mcp.auth.session import UserSessionProvider, refresh_margin
from qlik_admin_mcp.errors import AuthError, AuthRequiredError


class FakeTransport:
    """Stands in for QlikClient.unchecked."""

    def __init__(self, responses: dict) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str, str | None]] = []

    async def unchecked(self, method, url, *, json_body=None, headers=None):
        grant = (json_body or {}).get("grant_type")
        self.calls.append((method, url, grant))
        key = grant or url.rsplit("/api/", 1)[-1]
        value = self.responses.get(key)
        if callable(value):
            value = value()
        return value if value else (404, "{}")

    def grants(self, grant_type: str) -> int:
        return sum(1 for call in self.calls if call[2] == grant_type)


def token_response(**overrides) -> tuple[int, str]:
    payload = {
        "access_token": "access-token-aaaaaaaaaaaa",
        "refresh_token": "refresh-token-rotated-bbbb",
        # Observed on the live tenant: lowercase, and six hours.
        "token_type": "bearer",
        "expires_in": 21600,
        "scope": "offline_access user_default",
    }
    payload.update(overrides)
    return 200, json.dumps(payload)


@pytest.mark.parametrize(
    "expires_in,expected",
    [(21600, 300.0), (3600, 300.0), (1200, 120.0), (300, 60.0), (10, 60.0)],
)
def test_refresh_margin_is_capped_and_floored(expires_in, expected):
    assert refresh_margin(expires_in) == expected


async def test_no_session_raises_and_makes_no_request(config, store):
    transport = FakeTransport({})
    provider = UserSessionProvider(config, store, transport)
    with pytest.raises(AuthRequiredError, match="qlikcloud_login"):
        await provider.headers()
    assert transport.calls == []
    assert provider.describe() == "not signed in"


async def test_access_token_is_cached(config, store, session_record):
    store.save(session_record)
    transport = FakeTransport({"refresh_token": token_response})
    provider = UserSessionProvider(config, store, transport)

    first = await provider.headers()
    second = await provider.headers()

    assert first == second
    assert transport.grants("refresh_token") == 1


async def test_lowercase_token_type_is_normalized_to_bearer(config, store, session_record):
    """The tenant answers "bearer"; we send the canonical "Bearer"."""
    store.save(session_record)
    provider = UserSessionProvider(
        config, store, FakeTransport({"refresh_token": token_response})
    )
    headers = await provider.headers()
    assert headers["Authorization"].startswith("Bearer ")


async def test_sign_in_identity_lookup_is_authenticated(config, store):
    """Regression: users/me during sign-in went out with no Authorization header.

    unchecked() sends no auth of its own, so _fetch_me has to build the header
    from the token it just received. Without it the tenant edge answers 401 and
    sign-in fails after the code has already been consumed.
    """
    calls: list[dict] = []

    class RecordingTransport:
        async def unchecked(self, method, url, *, json_body=None, headers=None):
            calls.append({"method": method, "url": url, "headers": headers or {}})
            if url.endswith("/oauth/token"):
                return token_response()
            if url.endswith("/api/v1/users/me"):
                if "Authorization" not in (headers or {}):
                    return 401, "<html>401 Authorization Required</html>"
                return 200, json.dumps({"id": "u9", "name": "Consumer", "subject": "s9"})
            return 404, "{}"

    provider = UserSessionProvider(config, store, RecordingTransport())
    session, _granted = await provider._exchange_code("code-1", "verifier-1", "http://localhost:1/callback")

    assert session.user_id == "u9"
    me_call = next(c for c in calls if c["url"].endswith("/api/v1/users/me"))
    assert me_call["headers"]["Authorization"].startswith("Bearer ")
    token_call = next(c for c in calls if c["url"].endswith("/oauth/token"))
    assert "Authorization" not in token_call["headers"]


async def test_single_flight_refresh(config, store, session_record):
    store.save(session_record)
    transport = FakeTransport({"refresh_token": token_response})
    provider = UserSessionProvider(config, store, transport)

    await asyncio.gather(*[provider.headers() for _ in range(10)])

    assert transport.grants("refresh_token") == 1


async def test_rotated_refresh_token_is_persisted(config, store, session_record):
    store.save(session_record)
    provider = UserSessionProvider(
        config, store, FakeTransport({"refresh_token": token_response})
    )
    await provider.headers()

    reloaded = store.load_active(config.tenant_url, config.client_id)
    assert reloaded is not None
    assert reloaded.refresh_token == "refresh-token-rotated-bbbb"


async def test_invalidate_forces_one_refresh(config, store, session_record):
    store.save(session_record)
    transport = FakeTransport({"refresh_token": token_response})
    provider = UserSessionProvider(config, store, transport)

    await provider.headers()
    await provider.invalidate()
    await provider.headers()

    assert transport.grants("refresh_token") == 2


async def test_invalid_grant_clears_the_session(config, store, session_record):
    store.save(session_record)
    transport = FakeTransport(
        {
            "refresh_token": lambda: (
                400,
                json.dumps({"error": "invalid_grant", "error_description": "expired"}),
            )
        }
    )
    provider = UserSessionProvider(config, store, transport)

    with pytest.raises(AuthRequiredError, match="qlikcloud_login"):
        await provider.headers()

    assert store.load_active(config.tenant_url, config.client_id) is None
    assert transport.grants("refresh_token") == 1  # no retry


async def test_server_error_keeps_the_session(config, store, session_record):
    store.save(session_record)
    provider = UserSessionProvider(
        config, store, FakeTransport({"refresh_token": lambda: (503, "gateway down")})
    )
    with pytest.raises(AuthError) as excinfo:
        await provider.headers()
    assert not isinstance(excinfo.value, AuthRequiredError)
    assert store.load_active(config.tenant_url, config.client_id) is not None


async def test_malformed_token_response_rejected(config, store, session_record):
    store.save(session_record)
    provider = UserSessionProvider(
        config, store, FakeTransport({"refresh_token": lambda: (200, '{"token_type":"bearer"}')})
    )
    with pytest.raises(AuthError, match="access_token"):
        await provider.headers()


async def test_seconds_until_refresh_reflects_the_margin(config, store, session_record):
    store.save(session_record)
    provider = UserSessionProvider(
        config, store, FakeTransport({"refresh_token": token_response})
    )
    await provider.headers()
    remaining = provider.seconds_until_refresh()
    assert remaining is not None
    assert 21600 - 300 - 5 < remaining <= 21600 - 300


async def test_token_never_appears_in_logs_or_errors(config, store, session_record, caplog):
    store.save(session_record)
    provider = UserSessionProvider(
        config,
        store,
        FakeTransport({"refresh_token": lambda: token_response(access_token="SENTINEL-TOKEN-VALUE")}),
    )
    with caplog.at_level(logging.DEBUG, logger="qlik_admin_mcp"):
        await provider.headers()
    assert "SENTINEL-TOKEN-VALUE" not in caplog.text

    # And a later error message must not carry it either.
    from qlik_admin_mcp.errors import redact

    assert "SENTINEL-TOKEN-VALUE" not in redact("token=SENTINEL-TOKEN-VALUE")


async def test_exchange_failure_is_not_retried(config, store):
    """A failed exchange consumes the code, so one attempt is all there is."""
    transport = FakeTransport(
        {
            "authorization_code": lambda: (
                400,
                json.dumps({"error": "invalid_grant", "error_description": "code used"}),
            )
        }
    )
    provider = UserSessionProvider(config, store, transport)
    with pytest.raises(AuthError, match="Could not complete sign-in"):
        await provider._exchange_code("thecode", "theverifier", "http://localhost:1/callback")
    assert transport.grants("authorization_code") == 1


async def test_exchange_reports_redirect_uri_mismatch_with_the_uri_sent(config, store):
    transport = FakeTransport(
        {
            "authorization_code": lambda: (
                400,
                json.dumps({"error": "invalid_request", "error_description": "redirect_uri"}),
            )
        }
    )
    provider = UserSessionProvider(config, store, transport)
    with pytest.raises(AuthError) as excinfo:
        await provider._exchange_code("c", "v", "http://localhost:9999/callback")
    message = str(excinfo.value)
    assert "http://localhost:9999/callback" in message
    assert "http://localhost/callback" in message  # what to register


async def test_successful_exchange_stores_session_from_users_me(config, store):
    transport = FakeTransport(
        {
            "authorization_code": token_response,
            "v1/users/me": lambda: (
                200,
                json.dumps(
                    {
                        "id": "u9",
                        "name": "Real User",
                        "subject": "IDP\\real",
                        "email": "real@example.com",
                    }
                ),
            ),
        }
    )
    provider = UserSessionProvider(config, store, transport)
    session, granted = await provider._exchange_code("c", "v", "http://localhost:1/callback")

    assert session.user_id == "u9"
    assert session.user_name == "Real User"
    assert granted == ("offline_access", "user_default")
    assert store.load_active(config.tenant_url, config.client_id).user_id == "u9"


async def test_identity_is_not_parsed_from_the_access_token(config, store):
    """The access token has no sub/scope claim; users/me is the only source."""
    import inspect

    from qlik_admin_mcp.auth import session as session_module

    source = inspect.getsource(session_module)
    assert "b64decode" not in source
    assert "jwt" not in source.lower()
