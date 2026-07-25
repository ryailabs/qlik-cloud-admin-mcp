"""URL building: canonicalization, rejections, and the credential deny-list."""

from __future__ import annotations

import httpx
import pytest
import respx

from tests.conftest import TENANT


@pytest.mark.parametrize(
    "path,expected",
    [
        ("/api/v1/spaces", f"{TENANT}/api/v1/spaces"),
        ("api/v1/spaces", f"{TENANT}/api/v1/spaces"),
        # The legacy qlik-cli form keeps working, silently and permanently.
        ("v1/spaces", f"{TENANT}/api/v1/spaces"),
        ("/v1/spaces", f"{TENANT}/api/v1/spaces"),
        ("v1/users/me", f"{TENANT}/api/v1/users/me"),
        (
            "data-governance/data-products/dp1",
            f"{TENANT}/api/data-governance/data-products/dp1",
        ),
        (
            "/api/data-governance/data-sets/ds1",
            f"{TENANT}/api/data-governance/data-sets/ds1",
        ),
    ],
)
def test_canonicalization(client, path, expected):
    assert client.build_url(path) == expected


@pytest.mark.parametrize(
    "path",
    [
        "https://other.example.com/api/v1/spaces",
        "http://other.example.com/api/v1/spaces",
        "//evil.example.com/x",
        "ws://other.example.com/api/v1/spaces",
        "ftp://other.example.com/x",
        "/api/v1/../../oauth/token",
        "v1/../../etc/passwd",
        "",
        "   ",
    ],
)
def test_rejected_paths(client, path):
    with pytest.raises(ValueError):
        client.build_url(path)


@pytest.mark.parametrize(
    "path",
    [
        # Qlik's lineage endpoints embed a QRI, which contains "://" mid-path.
        "/api/v1/lineage-graphs/nodes/qri:app:sense://APP1/overview",
        "api/v1/lineage-graphs/nodes/qri:qdf:space://SPACE1/lineage",
        "/api/v1/data-sets/qri:db:snowflake://host/table",
    ],
)
def test_a_qri_inside_the_path_is_not_a_redirect(client, path):
    """Regression: rejecting "://" anywhere made every lineage path unreachable.

    A scheme only redirects the request when it starts the path. These stay on the
    configured tenant, which is what the guard actually exists to enforce.
    """
    url = client.build_url(path)
    assert url.startswith(TENANT + "/api/v1/")
    assert "qri:" in url


@pytest.mark.parametrize(
    "path",
    [
        "oauth/token",
        "/oauth/token",
        "oauth/authorize",
        "oauth/register",
        "/api/oauth/token",
        "/api/v1/api-keys",
        "v1/api-keys",
        "/api/v1/api-keys/abc123",
        "/api/v1/API-Keys",
        "/api/v1/api-keys?limit=1",
        "/api/v1/oauth-clients",
        "v1/oauth-clients/abc",
        "/api/v1/oauth-tokens",
        "v1/oauth-tokens/abc",
        "/api/v1/csrf-token",
    ],
)
def test_credential_endpoints_are_denied(client, path):
    with pytest.raises(PermissionError, match="credential endpoint"):
        client.build_url(path)


def test_deny_list_is_not_overridable_by_env(client, monkeypatch):
    monkeypatch.setenv("QLIK_ALLOW_CREDENTIAL_ENDPOINTS", "1")
    monkeypatch.setenv("QLIK_DISABLE_DENY_LIST", "true")
    with pytest.raises(PermissionError):
        client.build_url("/api/v1/api-keys")


def test_lookalike_paths_still_allowed(client):
    """The deny-list must not swallow legitimate neighbours."""
    assert client.build_url("/api/v1/api-keys-usage").endswith("/api/v1/api-keys-usage")
    assert client.build_url("v1/oauth-clients-report").endswith("/api/v1/oauth-clients-report")


async def test_query_params_are_encoded(client):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={}))
        await client.get("/api/v1/spaces", params={"name": "Recycle Bin"})

    url = str(route.calls[0].request.url)
    assert "Recycle%20Bin" in url or "Recycle+Bin" in url
    assert "Recycle Bin" not in url


async def test_user_agent_is_sent(client):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/spaces").mock(return_value=httpx.Response(200, json={}))
        await client.get("/api/v1/spaces")

    assert route.calls[0].request.headers["user-agent"].startswith("qlik-cloud-admin-mcp/")


async def test_get_absolute_rejects_other_hosts(client):
    with pytest.raises(ValueError, match="refusing to follow"):
        await client.get_absolute("https://evil.example.com/api/v1/spaces")
