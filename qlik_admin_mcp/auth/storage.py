"""Where the refresh token lives.

The refresh token is the only long-lived secret in the system. It goes in the OS
keychain when one is usable, and in a 0600 file otherwise. Never in the project
directory, never in .env: a gitignored .env is one `git add -f` from being
published.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..errors import QlikError, register_secret

log = logging.getLogger(__name__)

_SERVICE = "qlik-cloud-admin-mcp"
_LOCK_STALE_SECONDS = 30.0
_LOCK_WAIT_SECONDS = 10.0

try:  # keyring is a hard dependency but a soft requirement
    import keyring  # type: ignore
    from keyring.errors import KeyringError  # type: ignore
except Exception:  # pragma: no cover - exercised on headless installs
    keyring = None  # type: ignore

    class KeyringError(Exception):  # type: ignore
        pass


class StorageError(QlikError):
    """The session store could not be read or written safely."""


@dataclass
class Session:
    tenant_url: str
    client_id: str
    subject: str
    user_id: str
    user_name: str
    email: str | None
    refresh_token: str
    scopes: tuple[str, ...] = ()
    created_at: str = ""

    @property
    def key(self) -> str:
        return session_key(self.tenant_url, self.client_id, self.user_id)

    def label(self) -> str:
        return f"{self.user_name} ({self.user_id})"


def session_key(tenant_url: str, client_id: str, user_id: str) -> str:
    return f"{tenant_url}|{client_id}|{user_id}"


def _account_name(key: str) -> str:
    """Stable, non-identifying keychain account name."""
    return hashlib.sha256(key.encode()).hexdigest()[:32]


def _config_dir() -> Path:
    if os.name == "nt":  # pragma: no cover - not exercised on macOS/Linux CI
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / _SERVICE


@dataclass
class _Index:
    """Non-secret session metadata, plus which account is active."""

    sessions: dict[str, dict] = field(default_factory=dict)
    active: dict[str, str] = field(default_factory=dict)  # tenant|client -> key


class _FileLock:
    """Cross-process lock for the index file. Breaks locks older than 30s."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._fd: int | None = None

    def __enter__(self) -> "_FileLock":
        deadline = time.monotonic() + _LOCK_WAIT_SECONDS
        while True:
            try:
                self._fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                return self
            except FileExistsError:
                try:
                    age = time.time() - self.path.stat().st_mtime
                except FileNotFoundError:
                    continue
                if age > _LOCK_STALE_SECONDS:
                    log.debug("breaking stale session lock (%.0fs old)", age)
                    self.path.unlink(missing_ok=True)
                    continue
                if time.monotonic() > deadline:
                    raise StorageError(
                        f"another process is holding the session lock at {self.path}. "
                        "If no other assistant window is signing in, delete that file."
                    )
                time.sleep(0.05)

    def __exit__(self, *exc_info) -> None:
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        self.path.unlink(missing_ok=True)


class SessionStore:
    """Reads and writes sessions. Secrets go to the keychain when available."""

    def __init__(self, directory: Path | None = None, use_keyring: bool | None = None) -> None:
        self.dir = directory or _config_dir()
        self.index_path = self.dir / "sessions.json"
        self.lock_path = self.dir / "sessions.json.lock"
        self._use_keyring = self._probe_keyring() if use_keyring is None else use_keyring

    # -- backend ---------------------------------------------------------------

    @staticmethod
    def _probe_keyring() -> bool:
        if keyring is None:
            return False
        try:
            backend = keyring.get_keyring()
            if "fail" in type(backend).__module__.lower():
                return False
            # A read is enough to know the backend answers without prompting.
            keyring.get_password(_SERVICE, "__probe__")
            return True
        except Exception:  # pragma: no cover - depends on the host
            return False

    @property
    def backend(self) -> str:
        return "OS keychain" if self._use_keyring else f"file ({self.index_path})"

    # -- index ---------------------------------------------------------------

    def _ensure_dir(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            self.dir.chmod(0o700)
        except OSError:  # pragma: no cover - unusual filesystems
            log.debug("could not chmod 0700 %s", self.dir)

    def _read_index(self) -> _Index:
        try:
            raw = self.index_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return _Index()
        except OSError as exc:
            raise StorageError(f"cannot read {self.index_path}: {exc}") from exc
        try:
            data = json.loads(raw or "{}")
        except json.JSONDecodeError:
            log.warning("session index at %s is corrupt; starting fresh", self.index_path)
            return _Index()
        return _Index(sessions=data.get("sessions", {}), active=data.get("active", {}))

    def _write_index(self, index: _Index) -> None:
        self._ensure_dir()
        payload = json.dumps({"sessions": index.sessions, "active": index.active}, indent=2)
        fd, tmp = tempfile.mkstemp(dir=str(self.dir), prefix=".sessions-", suffix=".tmp")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp, self.index_path)  # atomic: never a truncated index
        except OSError as exc:
            Path(tmp).unlink(missing_ok=True)
            raise StorageError(f"cannot write {self.index_path}: {exc}") from exc
        self._verify_mode(self.index_path)

    def _verify_mode(self, path: Path) -> None:
        if os.name == "nt":  # pragma: no cover
            return
        try:
            mode = path.stat().st_mode & 0o777
        except OSError as exc:
            raise StorageError(f"cannot stat {path}: {exc}") from exc
        if mode & 0o077:
            try:
                path.chmod(0o600)
            except OSError as exc:
                raise StorageError(
                    f"{path} is readable by other users ({mode:o}) and could not be "
                    "restricted. Refusing to store a refresh token there."
                ) from exc
            if path.stat().st_mode & 0o077:
                raise StorageError(
                    f"{path} is still readable by other users. Refusing to store a "
                    "refresh token there."
                )

    # -- public API ----------------------------------------------------------

    def save(self, session: Session, *, make_active: bool = True) -> None:
        register_secret(session.refresh_token)
        with _FileLock(self._locked_dir()):
            index = self._read_index()
            record = asdict(session)
            record["scopes"] = list(session.scopes)
            token = record.pop("refresh_token")
            if self._use_keyring:
                try:
                    keyring.set_password(_SERVICE, _account_name(session.key), token)
                    record["token_backend"] = "keyring"
                except KeyringError as exc:  # pragma: no cover - host dependent
                    log.warning("keychain write failed (%s); falling back to file", exc)
                    self._use_keyring = False
            if not self._use_keyring:
                record["refresh_token"] = token
                record["token_backend"] = "file"
            index.sessions[session.key] = record
            if make_active:
                index.active[self._scope_key(session.tenant_url, session.client_id)] = session.key
            self._write_index(index)

    def load_active(self, tenant_url: str, client_id: str) -> Session | None:
        index = self._read_index()
        key = index.active.get(self._scope_key(tenant_url, client_id))
        if not key:
            return None
        return self._hydrate(index, key)

    def load(self, tenant_url: str, client_id: str, user_id: str) -> Session | None:
        index = self._read_index()
        return self._hydrate(index, session_key(tenant_url, client_id, user_id))

    def list_sessions(self, tenant_url: str, client_id: str) -> list[dict]:
        """Non-secret metadata for every stored account on this tenant+client."""
        index = self._read_index()
        prefix = f"{tenant_url}|{client_id}|"
        active = index.active.get(self._scope_key(tenant_url, client_id))
        out = []
        for key, record in index.sessions.items():
            if not key.startswith(prefix):
                continue
            out.append(
                {
                    "user_name": record.get("user_name"),
                    "user_id": record.get("user_id"),
                    "subject": record.get("subject"),
                    "scopes": tuple(record.get("scopes", ())),
                    "created_at": record.get("created_at"),
                    "active": key == active,
                }
            )
        return out

    def delete(self, tenant_url: str, client_id: str, user_id: str) -> bool:
        """Remove one session. Raises StorageError if the secret cannot be removed."""
        key = session_key(tenant_url, client_id, user_id)
        with _FileLock(self._locked_dir()):
            index = self._read_index()
            record = index.sessions.pop(key, None)
            scope = self._scope_key(tenant_url, client_id)
            if index.active.get(scope) == key:
                index.active.pop(scope, None)
            self._write_index(index)
        if record is None:
            return False
        if record.get("token_backend") == "keyring" and keyring is not None:
            try:
                keyring.delete_password(_SERVICE, _account_name(key))
            except Exception as exc:
                # Never let a logout look successful when the secret is still there.
                raise StorageError(
                    f"the session record was removed but the keychain entry could not "
                    f"be deleted: {exc}. Remove the '{_SERVICE}' entry manually."
                ) from exc
        return True

    def delete_all(self, tenant_url: str, client_id: str) -> int:
        count = 0
        for meta in self.list_sessions(tenant_url, client_id):
            if self.delete(tenant_url, client_id, meta["user_id"]):
                count += 1
        return count

    # -- internals -----------------------------------------------------------

    def _locked_dir(self) -> Path:
        self._ensure_dir()
        return self.lock_path

    @staticmethod
    def _scope_key(tenant_url: str, client_id: str) -> str:
        return f"{tenant_url}|{client_id}"

    def _hydrate(self, index: _Index, key: str) -> Session | None:
        record = index.sessions.get(key)
        if not record:
            return None
        record = dict(record)
        backend = record.pop("token_backend", "file")
        token = record.pop("refresh_token", None)
        if backend == "keyring":
            if keyring is None:
                log.warning("session was stored in the keychain but keyring is unavailable")
                return None
            try:
                token = keyring.get_password(_SERVICE, _account_name(key))
            except Exception as exc:  # pragma: no cover - host dependent
                log.warning("keychain read failed: %s", exc)
                return None
        if not token:
            return None
        register_secret(token)
        record["scopes"] = tuple(record.get("scopes", ()))
        return Session(refresh_token=token, **record)
