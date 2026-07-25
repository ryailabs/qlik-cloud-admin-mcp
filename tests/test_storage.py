"""Session persistence: permissions, atomicity, multiple accounts, deletion."""

from __future__ import annotations

import json
import os
import stat

import pytest

from qlik_admin_mcp.auth.storage import Session, SessionStore, StorageError


def _replace(record: Session, **changes) -> Session:
    data = record.__dict__.copy()
    data.update(changes)
    return Session(**data)


def test_directory_and_index_permissions(store, session_record):
    store.save(session_record)
    assert stat.S_IMODE(store.dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(store.index_path.stat().st_mode) == 0o600


def test_round_trip(store, session_record, config):
    store.save(session_record)
    loaded = store.load_active(config.tenant_url, config.client_id)
    assert loaded is not None
    assert loaded.refresh_token == session_record.refresh_token
    assert loaded.user_name == "User One"
    assert loaded.scopes == ("user_default", "offline_access")


def test_lock_file_is_released(store, session_record):
    store.save(session_record)
    assert not store.lock_path.exists()


def test_multiple_accounts_and_active_pointer(store, session_record, config):
    store.save(session_record)
    second = _replace(
        session_record, user_id="u2", user_name="User Two", refresh_token="refresh-two-cccccccc"
    )
    store.save(second)

    sessions = store.list_sessions(config.tenant_url, config.client_id)
    assert len(sessions) == 2
    assert [s["user_name"] for s in sessions if s["active"]] == ["User Two"]
    assert store.load_active(config.tenant_url, config.client_id).user_id == "u2"
    # Metadata listing must never carry the secret.
    assert all("refresh_token" not in s for s in sessions)


def test_save_without_making_active(store, session_record, config):
    store.save(session_record)
    other = _replace(session_record, user_id="u3", refresh_token="refresh-three-dddddddd")
    store.save(other, make_active=False)
    assert store.load_active(config.tenant_url, config.client_id).user_id == "u1"


def test_delete_removes_record_and_clears_active(store, session_record, config):
    store.save(session_record)
    assert store.delete(config.tenant_url, config.client_id, "u1") is True
    assert store.load_active(config.tenant_url, config.client_id) is None
    assert store.delete(config.tenant_url, config.client_id, "u1") is False


def test_delete_all(store, session_record, config):
    store.save(session_record)
    store.save(_replace(session_record, user_id="u2", refresh_token="refresh-two-cccccccc"))
    assert store.delete_all(config.tenant_url, config.client_id) == 2
    assert store.list_sessions(config.tenant_url, config.client_id) == []


def test_corrupt_index_is_tolerated(store, session_record, config):
    store.save(session_record)
    store.index_path.write_text("{not json", encoding="utf-8")
    assert store.load_active(config.tenant_url, config.client_id) is None


def test_atomic_write_leaves_no_partial_file(store, session_record):
    store.save(session_record)
    before = store.index_path.read_text(encoding="utf-8")
    json.loads(before)  # valid JSON, not truncated
    assert not any(p.name.startswith(".sessions-") for p in store.dir.iterdir())


def test_write_always_lands_at_0600_even_over_a_loose_file(store, session_record):
    """A pre-existing world-readable index cannot survive a save.

    The write is atomic (fresh temp file at 0600, then rename), so the permissive
    mode is replaced rather than inherited.
    """
    store.save(session_record)
    os.chmod(store.index_path, 0o644)
    store.save(session_record)
    assert stat.S_IMODE(store.index_path.stat().st_mode) == 0o600


def test_unfixable_permissions_are_refused(store, session_record, monkeypatch):
    """If the mode cannot be tightened, refuse to store the refresh token there."""
    store.save(session_record)
    os.chmod(store.index_path, 0o644)

    # Simulate a filesystem that silently ignores chmod.
    monkeypatch.setattr("pathlib.Path.chmod", lambda self, mode: None)
    with pytest.raises(StorageError, match="readable by other users"):
        store._verify_mode(store.index_path)


def test_backend_label_reports_the_file_fallback(store):
    assert "file" in store.backend


def test_session_key_scopes_by_tenant_and_client(store, session_record, config):
    store.save(session_record)
    assert store.load("https://other.eu.qlikcloud.com", config.client_id, "u1") is None
    assert store.load(config.tenant_url, "other-client", "u1") is None
    assert store.load(config.tenant_url, config.client_id, "u1") is not None


def test_keyring_backend_keeps_the_index_secret_free(tmp_path, session_record, config):
    """Only runs where a usable keychain exists; asserts no token in the file."""
    store = SessionStore(directory=tmp_path / "kc", use_keyring=None)
    if not store._use_keyring:
        pytest.skip("no usable keychain backend on this host")

    record = _replace(
        session_record, user_id="kc1", refresh_token="refresh-keychain-eeeeeeee"
    )
    try:
        store.save(record)
        raw = store.index_path.read_text(encoding="utf-8")
        assert "refresh-keychain-eeeeeeee" not in raw
        assert '"token_backend": "keyring"' in raw

        loaded = store.load_active(config.tenant_url, config.client_id)
        assert loaded is not None
        assert loaded.refresh_token == "refresh-keychain-eeeeeeee"
    finally:
        store.delete(config.tenant_url, config.client_id, "kc1")
    assert store.load(config.tenant_url, config.client_id, "kc1") is None
