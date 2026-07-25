"""Retry policy, 401 handling, pooling, and stdout hygiene."""

from __future__ import annotations

import asyncio
from email.utils import formatdate

import httpx
import pytest
import respx

from qlik_admin_mcp.client import MAX_RETRIES, QlikClient
from qlik_admin_mcp.errors import AuthRequiredError, QlikApiError, TransportError, format_error
from tests.conftest import TENANT, StubAuth


async def test_5xx_retried_on_get(client, no_sleep):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/spaces").mock(
            side_effect=[
                httpx.Response(503),
                httpx.Response(503),
                httpx.Response(200, json={"data": []}),
            ]
        )
        response = await client.get("/api/v1/spaces")

    assert response.status == 200
    assert route.call_count == 3


async def test_5xx_not_retried_on_post(client, no_sleep):
    """A mutation may already have committed; surface it instead of replaying."""
    with respx.mock(base_url=TENANT) as mock:
        route = mock.post("/api/v1/apps").mock(return_value=httpx.Response(503))
        with pytest.raises(QlikApiError) as excinfo:
            await client.post("/api/v1/apps", json_body={})

    assert route.call_count == 1
    assert "transient" in format_error(excinfo.value)


async def test_429_retried_on_post_with_retry_after(client, no_sleep):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.post("/api/v1/apps").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": "2"}),
                httpx.Response(201, json={"ok": True}),
            ]
        )
        response = await client.post("/api/v1/apps", json_body={})

    assert response.status == 201
    assert route.call_count == 2
    assert no_sleep == [2.0]  # the header wins over the jittered backoff


async def test_429_without_retry_after_uses_bounded_jitter(client, no_sleep):
    with respx.mock(base_url=TENANT) as mock:
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(429))
        with pytest.raises(QlikApiError):
            await client.get("/api/v1/spaces")

    assert len(no_sleep) == MAX_RETRIES
    assert all(0 <= delay <= 8.0 for delay in no_sleep)


async def test_retry_after_http_date_is_parsed_and_clamped(client, no_sleep):
    far_future = formatdate(timeval=None, usegmt=True)
    with respx.mock(base_url=TENANT) as mock:
        mock.get("/api/v1/spaces").mock(
            side_effect=[
                httpx.Response(429, headers={"Retry-After": far_future}),
                httpx.Response(200, json={}),
            ]
        )
        await client.get("/api/v1/spaces")

    assert len(no_sleep) == 1
    assert 0 <= no_sleep[0] <= 30.0


@pytest.mark.parametrize("status", [403, 404, 400, 409])
async def test_client_errors_are_never_retried(client, status):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/spaces").mock(return_value=httpx.Response(status))
        with pytest.raises(QlikApiError):
            await client.get("/api/v1/spaces")

    assert route.call_count == 1


async def test_403_reads_as_a_permission_result(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.get("/api/v1/spaces").mock(
            return_value=httpx.Response(
                403, json={"errors": [{"title": "Forbidden", "detail": "no access"}]}
            )
        )
        with pytest.raises(QlikApiError) as excinfo:
            await client.get("/api/v1/spaces")

    message = format_error(excinfo.value)
    assert "cannot elevate" in message
    # No hint that a workaround exists.
    assert "scope" not in message.lower()
    assert "admin" not in message.lower()


async def test_401_refreshes_once_then_succeeds(config, auth):
    api = QlikClient(config, auth)
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/users/me").mock(
            side_effect=[httpx.Response(401), httpx.Response(200, json={"name": "Me"})]
        )
        response = await api.get("/api/v1/users/me")

    assert response.status == 200
    assert route.call_count == 2
    assert auth.invalidations == 1
    await api.aclose()


async def test_second_401_is_terminal(client):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/users/me").mock(return_value=httpx.Response(401))
        with pytest.raises(QlikApiError) as excinfo:
            await client.get("/api/v1/users/me")

    assert route.call_count == 2
    assert "qlikcloud_login" in format_error(excinfo.value)


async def test_no_session_sends_no_request(config):
    class NoSession:
        async def headers(self):
            raise AuthRequiredError()

        async def invalidate(self):
            pass

        def describe(self):
            return "not signed in"

    api = QlikClient(config, NoSession())
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        route = mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200))
        with pytest.raises(AuthRequiredError):
            await api.get("/api/v1/spaces")

    assert route.call_count == 0
    await api.aclose()


async def test_connect_error_is_retried_then_reported(client, no_sleep):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/spaces").mock(side_effect=httpx.ConnectError("dns"))
        with pytest.raises(TransportError, match="t.eu.qlikcloud.com"):
            await client.get("/api/v1/spaces")

    assert route.call_count == MAX_RETRIES + 1


async def test_read_timeout_on_mutation_is_not_replayed(client):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.post("/api/v1/apps").mock(side_effect=httpx.ReadTimeout("slow"))
        with pytest.raises(TransportError, match="may have been applied"):
            await client.post("/api/v1/apps", json_body={})

    assert route.call_count == 1


async def test_read_timeout_on_get_is_retried(client, no_sleep):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/spaces").mock(
            side_effect=[httpx.ReadTimeout("slow"), httpx.Response(200, json={})]
        )
        response = await client.get("/api/v1/spaces")

    assert response.status == 200
    assert route.call_count == 2


async def test_single_async_client_across_concurrent_calls(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={}))
        await asyncio.gather(*[client.get("/api/v1/spaces") for _ in range(20)])

    assert client._client is not None
    inner = client._client
    await client.aclose()
    assert client._client is None
    assert inner.is_closed


async def test_concurrency_is_capped(config, auth):
    api = QlikClient(config, auth)
    in_flight = 0
    peak = 0

    async def handler(request):
        nonlocal in_flight, peak
        in_flight += 1
        peak = max(peak, in_flight)
        await asyncio.sleep(0.01)
        in_flight -= 1
        return httpx.Response(200, json={})

    with respx.mock(base_url=TENANT) as mock:
        mock.get("/api/v1/spaces").mock(side_effect=handler)
        await asyncio.gather(*[api.get("/api/v1/spaces") for _ in range(20)])

    assert peak <= 5
    await api.aclose()


async def test_nothing_is_written_to_stdout(client, capsys):
    with respx.mock(base_url=TENANT) as mock:
        mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={"data": []}))
        await client.get("/api/v1/spaces")

    assert capsys.readouterr().out == ""


async def test_per_request_read_timeout_is_applied(client):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.post("/api/v1/assistants/a/threads/t/interactions").mock(
            return_value=httpx.Response(200, json={})
        )
        await client.post(
            "/api/v1/assistants/a/threads/t/interactions",
            json_body={"prompt": "hi"},
            read_timeout=120.0,
        )

    assert route.calls[0].request.extensions["timeout"]["read"] == 120.0


async def test_204_and_empty_bodies(client):
    with respx.mock(base_url=TENANT) as mock:
        mock.delete("/api/v1/things/1").mock(return_value=httpx.Response(204))
        response = await client.delete("/api/v1/things/1")

    assert response.status == 204
    assert response.json is None
    assert response.data == []
