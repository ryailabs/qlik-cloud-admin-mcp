"""The sign-in flow: PKCE material, the authorize URL, the loopback listener.

The listener is real (bound to 127.0.0.1 on an ephemeral port); the browser is not.
"""

from __future__ import annotations

import base64
import hashlib
import socket
import threading
import urllib.request

import pytest

from qlik_admin_mcp.auth.pkce import (
    LoopbackListener,
    build_authorize_url,
    generate_pkce,
    new_state,
    state_matches,
)
from qlik_admin_mcp.config import SCOPES
from qlik_admin_mcp.errors import AuthError


def test_challenge_is_s256():
    pkce = generate_pkce()
    expected = (
        base64.urlsafe_b64encode(hashlib.sha256(pkce.verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    assert pkce.challenge == expected
    assert pkce.method == "S256"
    assert "=" not in pkce.challenge


def test_verifier_length_and_uniqueness():
    first, second = generate_pkce(), generate_pkce()
    assert 43 <= len(first.verifier) <= 128
    assert first.verifier != second.verifier


def test_state_comparison_is_strict():
    state = new_state()
    assert state_matches(state, state)
    assert not state_matches(state, state + "x")
    assert not state_matches(state, None)
    assert not state_matches(state, "")


def test_authorize_url_contents():
    pkce = generate_pkce()
    state = new_state()
    url = build_authorize_url(
        "https://t.eu.qlikcloud.com/oauth/authorize",
        client_id="cid",
        redirect_uri="http://localhost:12345/callback",
        scopes=SCOPES,
        state=state,
        pkce=pkce,
    )
    assert "response_type=code" in url
    assert "client_id=cid" in url
    assert "code_challenge_method=S256" in url
    assert f"code_challenge={pkce.challenge}" in url
    assert state in url
    assert "scope=user_default+offline_access" in url


def test_authorize_url_carries_no_secret_and_no_admin_scope():
    url = build_authorize_url(
        "https://t.eu.qlikcloud.com/oauth/authorize",
        client_id="cid",
        redirect_uri="http://localhost:1/callback",
        scopes=SCOPES,
        state=new_state(),
        pkce=generate_pkce(),
    )
    assert "client_secret" not in url
    assert "admin" not in url


def test_listener_binds_loopback_on_ephemeral_port():
    with LoopbackListener() as listener:
        assert listener.port > 0
        host, port = listener._servers[0].socket.getsockname()[:2]
        assert host == "127.0.0.1"  # never 0.0.0.0
        assert port == listener.port


def test_redirect_uri_uses_literal_localhost_and_callback_path():
    # The tenant exact-matches host and path but ignores the port, so the URI must
    # say localhost even though the socket is bound to 127.0.0.1.
    with LoopbackListener() as listener:
        assert listener.redirect_uri == f"http://localhost:{listener.port}/callback"


def _drive_callback(port: int, query: str) -> str:
    return urllib.request.urlopen(
        f"http://localhost:{port}/callback?{query}", timeout=5
    ).read().decode()


def test_callback_captured_and_page_leaks_nothing():
    state = new_state()
    with LoopbackListener() as listener:
        captured: dict = {}

        def wait():
            captured.update(listener.wait_for_callback(10))

        thread = threading.Thread(target=wait)
        thread.start()
        # A browser favicon request must not consume the one request we need.
        try:
            urllib.request.urlopen(f"http://localhost:{listener.port}/favicon.ico", timeout=5)
        except Exception:
            pass
        body = _drive_callback(listener.port, f"code=THECODE&state={state}")
        thread.join(12)

        assert captured.get("code") == "THECODE"
        assert captured.get("state") == state
        assert "THECODE" not in body
        assert state not in body
        # Self-contained page: no external requests from the browser.
        assert "http://" not in body and "https://" not in body


def test_listener_stops_accepting_after_the_callback():
    with LoopbackListener() as listener:
        port = listener.port
        thread = threading.Thread(target=lambda: listener.wait_for_callback(10))
        thread.start()
        _drive_callback(port, "code=abc&state=xyz")
        thread.join(12)

    probe = socket.socket()
    probe.settimeout(2)
    try:
        assert probe.connect_ex(("127.0.0.1", port)) != 0
    finally:
        probe.close()


def test_timeout_raises_and_releases_the_port():
    listener = LoopbackListener()
    listener.__enter__()
    port = listener.port
    with pytest.raises(AuthError, match="No response from the browser"):
        listener.wait_for_callback(0.2)

    probe = socket.socket()
    probe.settimeout(2)
    try:
        assert probe.connect_ex(("127.0.0.1", port)) != 0
    finally:
        probe.close()
        listener.close()


def test_wait_without_running_listener_raises():
    listener = LoopbackListener()
    with pytest.raises(AuthError):
        listener.wait_for_callback(1)
