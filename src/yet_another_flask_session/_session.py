"""Flask session lifecycle shared by the storage backends."""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
from abc import ABC, abstractmethod
from typing import Any

from flask import Flask, Request, Response
from flask.json.tag import TaggedJSONSerializer
from flask.sessions import SecureCookieSession, SessionInterface, SessionMixin

from ._telemetry import Backend, session_operation

# secrets.token_urlsafe(32) produces a 43-character URL-safe token.
_VALID_ID = re.compile(r"[A-Za-z0-9_-]{43}")


class _ServerSession(SecureCookieSession):
    """Reuse Flask's dictionary modification tracking, not its cookie signing."""

    def __init__(self, data: dict[str, Any] | None = None, *, sid: str | None = None) -> None:
        super().__init__(data)
        self.new = sid is None
        self._sid = sid
        self._save_failed = False
        self._cleared = False
        self._regeneration_pending = False

    def clear(self) -> None:
        super().clear()
        self._cleared = True


class _ServerSessionInterface(SessionInterface, ABC):
    """Keep the Flask-facing lifecycle separate from storage operations."""

    def __init__(self, *, key_prefix: str, backend: Backend) -> None:
        self._backend = backend
        self._key_prefix = key_prefix
        self._serializer = TaggedJSONSerializer()

    def _key(self, sid: str) -> str:
        digest = hashlib.sha256(sid.encode("ascii")).digest()
        encoded = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
        return self._key_prefix + encoded

    def open_session(self, app: Flask, request: Request) -> _ServerSession:
        sid = request.cookies.get(self.get_cookie_name(app))
        if sid is None:
            return _ServerSession()

        with session_operation(self._backend, "load") as operation:
            if not _VALID_ID.fullmatch(sid):
                operation.outcome = "invalid_identifier"
                return _ServerSession()

            data = operation.call_backend(self._load, self._key(sid))
            if data is None:
                # Never adopt a caller-supplied identifier for a new session.
                operation.outcome = "not_found"
                return _ServerSession()

            try:
                value = self._serializer.loads(data.decode("utf-8"))
            except (ValueError, TypeError, KeyError, IndexError, OverflowError):
                raise ValueError("Invalid stored session data") from None
            if not isinstance(value, dict):
                raise ValueError("Stored session data must be a dictionary")
            return _ServerSession(value, sid=sid)

    def save_session(self, app: Flask, session: SessionMixin | None, response: Response) -> None:
        # Flask may finalise an error response after open_session raised.
        if session is None:
            return
        if not isinstance(session, _ServerSession):
            raise TypeError("Expected a session created by this interface")
        if session.accessed:
            response.vary.add("Cookie")

        # Flask may finalise a second response after a failed save. Do not retry
        # an operation with an uncertain outcome or issue a cookie on failure.
        if session._save_failed:
            return
        try:
            self._save(app, session, response)
        except BaseException:
            session._save_failed = True
            raise

    def _save(self, app: Flask, session: _ServerSession, response: Response) -> None:
        name = self.get_cookie_name(app)
        domain = self.get_cookie_domain(app)
        path = self.get_cookie_path(app)
        secure = self.get_cookie_secure(app)
        httponly = self.get_cookie_httponly(app)
        samesite = self.get_cookie_samesite(app)
        partitioned = self.get_cookie_partitioned(app)

        if not session:
            if session.modified:
                if session._sid is not None:
                    with session_operation(self._backend, "clear") as operation:
                        if not operation.call_backend(self._delete, self._key(session._sid)):
                            operation.outcome = "not_found"
                response.delete_cookie(
                    name,
                    domain=domain,
                    path=path,
                    secure=secure,
                    httponly=httponly,
                    samesite=samesite,
                    partitioned=partitioned,
                )
                response.vary.add("Cookie")
            return

        # Flask applications commonly clear and repopulate sessions on login
        # or logout. Rotate rather than saving new data under the old ID.
        if session._cleared:
            self.regenerate(session)

        if not self.should_set_cookie(app, session):
            return

        # The server needs an expiry even for non-permanent browser cookies.
        lifetime_seconds = app.permanent_session_lifetime.total_seconds()
        if lifetime_seconds <= 0:
            raise ValueError("PERMANENT_SESSION_LIFETIME must be positive")
        expires = self.get_expiration_time(app, session)
        sid = session._sid
        if sid is None:
            with session_operation(self._backend, "create") as operation:
                data = self._serializer.dumps(dict(session)).encode("utf-8")
                # A conditional failure may be an SDK retry of a successful
                # create, not a collision. Never reuse the uncertain identifier.
                for _ in range(2):
                    sid = secrets.token_urlsafe(32)
                    if operation.call_backend(self._create, self._key(sid), data, lifetime_seconds):
                        break
                else:
                    operation.outcome = "unconfirmed"
                    raise RuntimeError("Could not confirm creation of a new session")
                operation.rotated = session._regeneration_pending
                session._regeneration_pending = False
        elif session.modified:
            with session_operation(self._backend, "update") as operation:
                data = self._serializer.dumps(dict(session)).encode("utf-8")
                if not operation.call_backend(self._update, self._key(sid), data, lifetime_seconds):
                    operation.outcome = "rejected"
                    raise RuntimeError("Session expired or was revoked during the request")
        else:
            with session_operation(self._backend, "refresh") as operation:
                if not operation.call_backend(self._refresh, self._key(sid), lifetime_seconds):
                    # No data change is being lost. Do not send a stale cookie or
                    # delete a cookie another concurrent response may have issued.
                    operation.outcome = "rejected"
                    return

        session._sid = sid
        session.new = False
        session._cleared = False
        response.set_cookie(
            name,
            sid,
            expires=expires,
            domain=domain,
            path=path,
            secure=secure,
            httponly=httponly,
            samesite=samesite,
            partitioned=partitioned,
        )
        response.vary.add("Cookie")

    def regenerate(self, session: SessionMixin) -> None:
        """Invalidate the old identifier and save the data under a new one.

        Call at authentication and privilege changes that do not clear the
        session. A new session has no persisted identifier yet and will
        receive one when it is saved.
        """
        if not isinstance(session, _ServerSession):
            raise TypeError("Expected a session created by this interface")
        if session._save_failed:
            raise RuntimeError("Cannot regenerate a failed session")
        if session._sid is None:
            return
        try:
            with session_operation(self._backend, "regenerate") as operation:
                if not operation.call_backend(self._delete, self._key(session._sid)):
                    operation.outcome = "rejected"
                    raise RuntimeError("Could not confirm revocation of the previous session")
        except BaseException:
            # A failed rotation must not subsequently save newly authenticated
            # data under the old identifier during Flask's error handling.
            session._save_failed = True
            raise
        session._sid = None
        session._regeneration_pending = True
        session.new = True
        session.modified = True

    @abstractmethod
    def _load(self, key: str) -> bytes | None:
        """Return active session data, or None for a missing/expired session."""

    @abstractmethod
    def _create(self, key: str, data: bytes, lifetime_seconds: float) -> bool:
        """Create only if the key does not already exist."""

    @abstractmethod
    def _update(self, key: str, data: bytes, lifetime_seconds: float) -> bool:
        """Replace data only while the existing session is active."""

    @abstractmethod
    def _refresh(self, key: str, lifetime_seconds: float) -> bool:
        """Extend only the expiry of an active session."""

    @abstractmethod
    def _delete(self, key: str) -> bool:
        """Delete an active session; return whether one was deleted."""
