"""The teeth of specs/005-permission-fidelity.md.

These tests assert that the server cannot exceed the signed-in user, structurally.
Do not delete or xfail anything here: each test maps to a clause of that spec, and
they are the reason the permission claim in the README is true rather than hoped for.
"""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pytest
import respx
from mcp.server.fastmcp import FastMCP

from qlik_admin_mcp.auth.session import UserSessionProvider
from qlik_admin_mcp.auth.pkce import build_authorize_url, generate_pkce, new_state
from qlik_admin_mcp.client import QlikClient
from qlik_admin_mcp.config import SCOPES
from qlik_admin_mcp.errors import QlikApiError, format_error
from qlik_admin_mcp.tools import register_tools
from tests.conftest import TENANT

PACKAGE = Path(__file__).resolve().parent.parent / "qlik_admin_mcp"

DENIED_PATHS = [
    "oauth/token",
    "/oauth/authorize",
    "/api/v1/api-keys",
    "/api/v1/oauth-clients",
    "/api/v1/oauth-tokens",
    "/api/v1/csrf-token",
]


def _sources() -> dict[Path, str]:
    return {p: p.read_text(encoding="utf-8") for p in PACKAGE.rglob("*.py")}


def test_no_admin_scope_is_requested():
    assert SCOPES == ("user_default", "offline_access")
    url = build_authorize_url(
        f"{TENANT}/oauth/authorize",
        client_id="cid",
        redirect_uri="http://localhost:1/callback",
        scopes=SCOPES,
        state=new_state(),
        pkce=generate_pkce(),
    )
    assert "admin" not in url


def test_scopes_are_a_constant_not_configuration():
    """No env var may widen the scopes."""
    source = (PACKAGE / "config.py").read_text(encoding="utf-8")
    scope_lines = [ln for ln in source.splitlines() if "SCOPES" in ln]
    assert scope_lines
    assert not any("getenv" in ln or "environ" in ln for ln in scope_lines)


def test_no_privileged_grant_or_credential_in_source():
    """client_credentials, impersonation, API keys and client secrets do not exist here.

    Matches are allowed only in redact()'s mask list and in comments explaining the
    absence — never in code that could build a request.
    """
    banned = ("client_credentials", "user-impersonation", "user_impersonation")
    offenders = []
    for path, text in _sources().items():
        for term in banned:
            for line_no, line in enumerate(text.splitlines(), start=1):
                if term in line:
                    offenders.append(f"{path.name}:{line_no}: {line.strip()}")
    assert not offenders, offenders


def test_credential_names_appear_only_in_redaction_and_ignore_lists():
    allowed_files = {"errors.py", "config.py"}
    offenders = []
    for path, text in _sources().items():
        for line_no, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"'):
                continue
            for term in ("client_secret", "api_key", "QLIK_API_KEY"):
                if term in line and path.name not in allowed_files:
                    offenders.append(f"{path.name}:{line_no}: {stripped}")
    assert not offenders, offenders


def test_a_present_api_key_is_reported_as_ignored(monkeypatch):
    """v0.2.0's credential must announce itself as dead, not fail silently."""
    from qlik_admin_mcp.config import ignored_credential_vars

    monkeypatch.delenv("QLIK_API_KEY", raising=False)
    assert list(ignored_credential_vars()) == []

    monkeypatch.setenv("QLIK_API_KEY", "eyJsomething-that-looks-like-a-key")
    assert "QLIK_API_KEY" in list(ignored_credential_vars())


async def test_an_api_key_in_the_environment_is_never_sent(client, monkeypatch):
    """A leftover QLIK_API_KEY must not reach the tenant in any form.

    Verified live too, but pinned here so a future change that reads the variable
    back in fails offline rather than on someone's tenant.
    """
    secret = "eyJapi-key-that-must-never-be-sent"
    monkeypatch.setenv("QLIK_API_KEY", secret)

    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/users/me").mock(
            return_value=httpx.Response(200, json={"id": "u1"})
        )
        await client.get("/api/v1/users/me")

    request = route.calls[0].request
    assert secret not in str(request.headers)
    assert secret not in (request.content or b"").decode("utf-8", "replace")
    # Authentication came from the session provider, not the environment.
    assert request.headers["Authorization"].endswith("access-token-aaaaaaaaaaaa")


async def test_403_produces_exactly_one_request(client):
    with respx.mock(base_url=TENANT) as mock:
        route = mock.get("/api/v1/apps/x").mock(return_value=httpx.Response(403))
        with pytest.raises(QlikApiError):
            await client.get("/api/v1/apps/x")

    assert route.call_count == 1


async def test_403_message_offers_no_workaround(client):
    exc = QlikApiError.from_response(
        status=403,
        headers={},
        text='{"errors":[{"title":"Forbidden","detail":"denied"}]}',
        method="GET",
        path="/api/v1/apps/x",
    )
    message = format_error(exc).lower()
    assert "cannot elevate" in message
    for hint in ("admin", "scope", "impersonat", "api key", "instead try"):
        assert hint not in message


@pytest.fixture
async def registered(config, auth, tmp_path):
    from qlik_admin_mcp.auth.storage import SessionStore

    api = QlikClient(config, auth)
    store = SessionStore(directory=tmp_path / "s", use_keyring=False)
    provider = UserSessionProvider(config, store, api)
    mcp = FastMCP("test")
    register_tools(mcp, client=api, session=provider, config_error=None)
    try:
        yield mcp, api
    finally:
        await api.aclose()


async def test_no_tool_exposes_an_identity_parameter(registered):
    mcp, _ = registered
    banned = re.compile(
        r"user|subject|impersonat|token|scope|tenant|client_id|as_who|run_as", re.IGNORECASE
    )
    offenders = []
    for tool in await mcp.list_tools():
        for param in (tool.inputSchema.get("properties") or {}):
            if banned.search(param):
                offenders.append(f"{tool.name}.{param}")
    assert not offenders, offenders


async def test_login_tool_takes_only_booleans_no_identity_or_endpoint(registered):
    """Sign-in is not steerable: the caller chooses nothing but how to prompt.

    No tenant, no client id, no user, no redirect URI, no scope — those all come
    from the admin's config, so a caller cannot point sign-in somewhere else or
    ask for an identity that is not their own.
    """
    mcp, _ = registered
    tools = {t.name: t for t in await mcp.list_tools()}
    schema = tools["qlikcloud_login"].inputSchema
    properties = schema.get("properties") or {}
    assert set(properties) == {"force", "switch_account"}
    for name, spec in properties.items():
        assert spec.get("type") == "boolean", (name, spec)


async def test_every_tool_states_the_permission_model(registered):
    mcp, _ = registered
    missing = [
        t.name for t in await mcp.list_tools() if "permission" not in (t.description or "").lower()
    ]
    assert not missing, missing


@pytest.mark.parametrize("path", DENIED_PATHS)
async def test_denied_paths_refused_by_every_generic_tool(registered, path):
    mcp, _ = registered
    calls = [
        ("qlikcloud_get", {"path": path}),
        ("qlikcloud_post", {"path": path, "body": "{}"}),
        ("qlikcloud_put", {"path": path, "body": "{}"}),
        ("qlikcloud_patch", {"path": path, "body": "{}"}),
        ("qlikcloud_delete", {"path": path}),
    ]
    for tool, args in calls:
        with respx.mock(assert_all_called=False) as mock:
            catch_all = mock.route().mock(return_value=httpx.Response(200, json={}))
            result = str(await mcp.call_tool(tool, args))
            # qlikcloud_delete has its own governance gate; the others hit the deny-list.
            assert catch_all.call_count == 0, f"{tool} sent a request for {path}"
            if tool != "qlikcloud_delete":
                assert "credential endpoint" in result


async def test_no_tool_output_can_contain_the_access_token(registered):
    mcp, _ = registered
    sentinel = "access-token-aaaaaaaaaaaa"  # StubAuth's token
    with respx.mock(base_url=TENANT, assert_all_called=False) as mock:
        mock.route().mock(return_value=httpx.Response(200, json={"data": [{"id": "x"}]}))
        for tool, args in [
            ("qlikcloud_get", {"path": "/api/v1/spaces"}),
            ("qlikcloud_health", {}),
            ("qlikcloud_post", {"path": "/api/v1/spaces", "body": "{}"}),
        ]:
            assert sentinel not in str(await mcp.call_tool(tool, args))


def test_no_file_read_shell_or_eval_tool_exists():
    """What keeps the session store unreachable from a prompt."""
    banned = ("subprocess", "os.system", "eval(", "exec(", "open(")
    tools_dir = PACKAGE / "tools"
    offenders = []
    for path in tools_dir.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for term in banned:
            if term in text:
                offenders.append(f"{path.name}: {term}")
    assert not offenders, offenders


def test_no_subprocess_or_qlik_cli_anywhere():
    for path, text in _sources().items():
        assert "subprocess" not in text, path
        assert "create_subprocess_exec" not in text, path
        lowered = text.lower()
        # References are fine in comments explaining the migration, not in code.
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith('"""') or not stripped:
                continue
            assert "qlik raw" not in stripped.lower(), f"{path}: {stripped}"
        del lowered
