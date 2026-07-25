"""Shared fixtures. No test in this suite touches the network."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from qlik_admin_mcp.auth.storage import Session, SessionStore
from qlik_admin_mcp.client import QlikClient
from qlik_admin_mcp.config import Config

TENANT = "https://t.eu.qlikcloud.com"
CLIENT_ID = "test-client-id"


@pytest.fixture
def config() -> Config:
    return Config.from_env(
        {"QLIK_TENANT_URL": TENANT, "QLIK_OAUTH_CLIENT_ID": CLIENT_ID}
    )


@pytest.fixture
def store(tmp_path: Path) -> SessionStore:
    # File backend explicitly: a test must never write to the developer's keychain.
    return SessionStore(directory=tmp_path / "store", use_keyring=False)


@pytest.fixture
def session_record(config: Config) -> Session:
    return Session(
        tenant_url=config.tenant_url,
        client_id=config.client_id,
        subject="IDP\\user-one",
        user_id="u1",
        user_name="User One",
        email="user.one@example.com",
        refresh_token="refresh-token-one-aaaaaaaa",
        scopes=("user_default", "offline_access"),
        created_at="2026-07-25T00:00:00+00:00",
    )


class StubAuth:
    """An AuthProvider that always has a token."""

    def __init__(self, token: str = "access-token-aaaaaaaaaaaa") -> None:
        self.token = token
        self.invalidations = 0
        self.header_calls = 0

    async def headers(self) -> dict[str, str]:
        self.header_calls += 1
        return {"Authorization": f"bearer {self.token}"}

    async def invalidate(self) -> None:
        self.invalidations += 1

    def describe(self) -> str:
        return "signed in as Stub"


@pytest.fixture
def auth() -> StubAuth:
    return StubAuth()


@pytest.fixture
async def client(config: Config, auth: StubAuth):
    api = QlikClient(config, auth)
    try:
        yield api
    finally:
        await api.aclose()


@pytest.fixture
def no_sleep(monkeypatch):
    """Make backoff instant, and record what would have been slept."""
    slept: list[float] = []
    real_sleep = asyncio.sleep

    async def fake_sleep(delay: float) -> None:
        slept.append(delay)
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)
    return slept
