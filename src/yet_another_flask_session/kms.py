"""Client-side Flask sessions encrypted with AWS KMS data keys."""

from __future__ import annotations

import base64
import binascii
import math
import secrets
import struct
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from threading import Lock
from typing import TYPE_CHECKING, Any

from botocore.exceptions import ClientError
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from flask import Flask, Request, Response
from flask.json.tag import TaggedJSONSerializer
from flask.sessions import SecureCookieSession, SessionInterface, SessionMixin
from werkzeug.http import dump_cookie

from ._telemetry import Operation, session_operation

if TYPE_CHECKING:
    from mypy_boto3_kms import KMSClient

# Version, data key creation time, cookie issuance time, session expiry,
# wrapped key length.
# Network byte order; the complete header and wrapped key are authenticated.
_HEADER = struct.Struct("!BQQQH")
_VERSION = 1
_MESSAGE_SALT_SIZE = 32
_NONCE_SIZE = 12
_TAG_SIZE = 16
_MAX_COOKIE_SIZE = 4093
_INVALID_KEY_ERRORS = {"InvalidCiphertextException", "IncorrectKeyException"}


@dataclass(frozen=True)
class _DataKey:
    created_at: int
    wrapped: bytes = field(repr=False)
    plaintext: bytes = field(repr=False)


class _DataKeyCache:
    """Process-local, bounded LRU cache with non-sliding entry expiry."""

    def __init__(self, capacity: int, lifetime: float) -> None:
        self._capacity = capacity
        self._lifetime = lifetime
        self._entries: OrderedDict[tuple[int, bytes], tuple[float, bytes]] = OrderedDict()
        self._lock = Lock()

    def get(self, created_at: int, wrapped: bytes) -> bytes | None:
        with self._lock:
            identity = (created_at, wrapped)
            entry = self._entries.get(identity)
            if entry is None:
                return None
            expires_at, plaintext = entry
            if expires_at <= time.monotonic():
                del self._entries[identity]
                return None
            self._entries.move_to_end(identity)
            return plaintext

    def put(self, key: _DataKey) -> None:
        if not self._capacity:
            return
        with self._lock:
            now = time.monotonic()
            # Purge expired entries on insertion. Do not extend the life of
            # keys already cached just because another cookie was verified.
            for identity, (expires_at, _) in list(self._entries.items()):
                if expires_at <= now:
                    del self._entries[identity]
            identity = (key.created_at, key.wrapped)
            if identity not in self._entries:
                self._entries[identity] = (now + self._lifetime, key.plaintext)
            self._entries.move_to_end(identity)
            while len(self._entries) > self._capacity:
                self._entries.popitem(last=False)


class _CookieSession(SecureCookieSession):
    def __init__(
        self,
        data: dict[str, Any] | None = None,
        *,
        data_key: _DataKey | None = None,
        expires_at: int | None = None,
    ) -> None:
        super().__init__(data)
        self.new = data_key is None
        self._data_key = data_key
        self._expires_at = expires_at
        self._rotate_key = False
        self._save_failed = False

    def clear(self) -> None:
        super().clear()
        self._rotate_key = True


class KMSCookieSessionInterface(SessionInterface):
    """Store authenticated, encrypted session data in a single browser cookie.

    Supply a synchronous KMS client, a symmetric encryption key identifier
    (preferably its immutable ARN), and a non-secret application/environment
    namespace. No persistent session store or Flask session secret is required.

    Data keys are specific to a session and are rotated when used for encryption
    after their configured lifetime. The process-local cache has a separate
    lifetime and capacity; a capacity of zero disables caching.

    Unlike the server-side interfaces, this interface cannot revoke existing
    cookie copies or prevent concurrent responses from restoring older data.
    """

    def __init__(
        self,
        client: KMSClient,
        *,
        key_id: str,
        application_name: str,
        data_key_lifetime: timedelta = timedelta(hours=1),
        cache_lifetime: timedelta = timedelta(hours=1),
        cache_capacity: int = 1024,
    ) -> None:
        if not key_id or not application_name:
            raise ValueError("A KMS key identifier and application namespace are required")
        if data_key_lifetime.total_seconds() < 1 or cache_lifetime.total_seconds() <= 0:
            raise ValueError("Data key lifetime must be at least one second and cache lifetime must be positive")
        if isinstance(cache_capacity, bool) or not isinstance(cache_capacity, int) or cache_capacity < 0:
            raise ValueError("Cache capacity must be a non-negative integer")
        self._client = client
        self._key_id = key_id
        self._application_name = application_name
        self._data_key_lifetime = data_key_lifetime.total_seconds()
        self._cache = _DataKeyCache(cache_capacity, cache_lifetime.total_seconds())
        self._serializer = TaggedJSONSerializer()

    def _encryption_context(self, created_at: int) -> dict[str, str]:
        return {
            "purpose": "yet-another-flask-session",
            "application": self._application_name,
            "data_key_created_at": str(created_at),
        }

    def _generate_key(self, created_at: int) -> _DataKey:
        response = self._client.generate_data_key(
            KeyId=self._key_id,
            KeySpec="AES_256",
            EncryptionContext=self._encryption_context(created_at),
        )
        plaintext = response["Plaintext"]
        wrapped = response["CiphertextBlob"]
        if len(plaintext) != 32 or not wrapped or len(wrapped) > _MAX_COOKIE_SIZE:
            raise ValueError("Invalid KMS data key response")
        return _DataKey(created_at, wrapped, plaintext)

    def _decrypt_key(self, created_at: int, wrapped: bytes) -> bytes:
        response = self._client.decrypt(
            KeyId=self._key_id,
            CiphertextBlob=wrapped,
            EncryptionContext=self._encryption_context(created_at),
        )
        plaintext = response["Plaintext"]
        if len(plaintext) != 32:
            raise ValueError("Invalid KMS data key response")
        return plaintext

    @staticmethod
    def _cookie_limit(app: Flask) -> int:
        configured = app.config["MAX_COOKIE_SIZE"]
        return min(_MAX_COOKIE_SIZE, configured) if configured > 0 else _MAX_COOKIE_SIZE

    @staticmethod
    def _message_cipher(data_key: bytes, message_salt: bytes) -> AESGCM:
        # Each cookie uses a distinct derived encryption key, rather than
        # relying solely on nonce uniqueness across independent Flask workers.
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=message_salt,
            info=b"yet-another-flask-session.cookie.v1",
        ).derive(data_key)
        return AESGCM(key)

    @staticmethod
    def _session_lifetime(app: Flask) -> float:
        lifetime = app.permanent_session_lifetime.total_seconds()
        if lifetime <= 0:
            raise ValueError("PERMANENT_SESSION_LIFETIME must be positive")
        return lifetime

    @staticmethod
    def _associated_data(header: bytes, cookie_name: str) -> bytes:
        # The length of the wrapped key is in the header, and the message
        # salt has a fixed length. The remaining data is the cookie name.
        return header + cookie_name.encode("utf-8")

    def open_session(self, app: Flask, request: Request) -> _CookieSession:
        name = self.get_cookie_name(app)
        value = request.cookies.get(name)
        if value is None:
            return _CookieSession()

        with session_operation("kms", "load") as operation:
            lifetime = self._session_lifetime(app)
            try:
                if len(value) > self._cookie_limit(app) or not value.isascii():
                    raise ValueError
                envelope = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
                # Reject alternate encodings and padding as well as malformed input.
                if base64.urlsafe_b64encode(envelope).decode("ascii").rstrip("=") != value:
                    raise ValueError
                version, created_at, issued_at, expires_at, wrapped_length = _HEADER.unpack_from(envelope)
                header_end = _HEADER.size + wrapped_length
                salt_end = header_end + _MESSAGE_SALT_SIZE
                nonce_end = salt_end + _NONCE_SIZE
                now = time.time()
                if (
                    version != _VERSION
                    or not wrapped_length
                    or len(envelope) < nonce_end + _TAG_SIZE
                    or not created_at <= issued_at <= now
                    or issued_at - created_at >= self._data_key_lifetime
                    or expires_at <= now
                    or issued_at >= expires_at
                    # Timestamps are rounded to whole seconds; the expiry
                    # may be rounded up from a fractional issuance time.
                    or expires_at > math.ceil(issued_at + lifetime) + 1
                ):
                    raise ValueError
            except (ValueError, binascii.Error, struct.error):
                operation.outcome = "invalid_cookie"
                return _CookieSession()

            wrapped = envelope[_HEADER.size : header_end]
            plaintext = self._cache.get(created_at, wrapped)
            cache_miss = plaintext is None
            if plaintext is None:
                try:
                    plaintext = operation.call_backend(self._decrypt_key, created_at, wrapped)
                except ClientError as error:
                    if error.response["Error"]["Code"] not in _INVALID_KEY_ERRORS:
                        raise
                    operation.outcome = "invalid_cookie"
                    return _CookieSession()

            try:
                cipher = self._message_cipher(plaintext, envelope[header_end:salt_end])
                data = cipher.decrypt(
                    envelope[salt_end:nonce_end],
                    envelope[nonce_end:],
                    self._associated_data(envelope[:salt_end], name),
                )
                result = self._serializer.loads(data.decode("utf-8"))
                if not isinstance(result, dict):
                    raise ValueError
            except (InvalidTag, ValueError, TypeError, KeyError, IndexError, OverflowError):
                operation.outcome = "invalid_cookie"
                return _CookieSession()
            # Only authenticated, successfully decoded cookies populate the cache.
            if expires_at <= time.time():
                operation.outcome = "invalid_cookie"
                return _CookieSession()
            key = _DataKey(created_at, wrapped, plaintext)
            if cache_miss:
                self._cache.put(key)
            return _CookieSession(result, data_key=key, expires_at=expires_at)

    def save_session(self, app: Flask, session: SessionMixin | None, response: Response) -> None:
        if session is None:
            return
        if not isinstance(session, _CookieSession):
            raise TypeError("Expected a session created by this interface")
        if session.accessed:
            response.vary.add("Cookie")
        if session._save_failed:
            return
        try:
            self._save(app, session, response)
        except BaseException:
            session._save_failed = True
            raise

    def _save(self, app: Flask, session: _CookieSession, response: Response) -> None:
        name = self.get_cookie_name(app)
        domain = self.get_cookie_domain(app)
        path = self.get_cookie_path(app)
        secure = self.get_cookie_secure(app)
        httponly = self.get_cookie_httponly(app)
        samesite = self.get_cookie_samesite(app)
        partitioned = self.get_cookie_partitioned(app)

        if not session:
            if session.modified:
                with session_operation("kms", "clear"):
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

        now = time.time()
        key = session._data_key
        rotate = key is not None and (session._rotate_key or now - key.created_at >= self._data_key_lifetime)
        refresh = self.should_set_cookie(app, session)
        if not refresh and not rotate:
            return

        if session._expires_at is not None and session._expires_at <= now:
            # A request whose cookie expired after loading cannot extend it.
            if session.modified:
                raise RuntimeError("Session expired during the request")
            return

        operation_name: Operation
        if key is None:
            operation_name = "create"
        elif rotate:
            operation_name = "regenerate"
        elif session.modified:
            operation_name = "update"
        else:
            operation_name = "refresh"

        with session_operation("kms", operation_name) as operation:
            lifetime = self._session_lifetime(app)
            data = self._serializer.dumps(dict(session)).encode("utf-8")
            # Fail early for data that cannot fit even without the wrapped key.
            if len(data) > self._cookie_limit(app) * 3 // 4:
                raise ValueError("Encrypted session cookie exceeds the configured size limit")

            now = time.time()
            generated_key = key is None or rotate or now - key.created_at >= self._data_key_lifetime
            if generated_key:
                key = operation.call_backend(self._generate_key, int(now))
            assert key is not None
            issue_time = time.time()
            issued_at = int(issue_time)
            if not 0 <= issue_time - key.created_at < self._data_key_lifetime:
                raise RuntimeError("Data key expired before the cookie could be issued")
            if refresh:
                expires_at = math.ceil(issue_time + lifetime)
            else:
                # Rotation on a read-only request must not extend the session.
                assert session._expires_at is not None
                expires_at = session._expires_at

            header = _HEADER.pack(_VERSION, key.created_at, issued_at, expires_at, len(key.wrapped)) + key.wrapped
            salt = secrets.token_bytes(_MESSAGE_SALT_SIZE)
            nonce = secrets.token_bytes(_NONCE_SIZE)
            cipher = self._message_cipher(key.plaintext, salt)
            ciphertext = cipher.encrypt(nonce, data, self._associated_data(header + salt, name))
            value = base64.urlsafe_b64encode(header + salt + nonce + ciphertext).decode("ascii").rstrip("=")
            # Check the actual Set-Cookie header, including cookie attributes,
            # before issuing it. Browsers can silently drop oversized cookies.
            header_value = dump_cookie(
                name,
                value,
                expires=datetime.fromtimestamp(expires_at, UTC) if session.permanent else None,
                domain=domain,
                path=path,
                secure=secure,
                httponly=httponly,
                samesite=samesite,
                partitioned=partitioned,
                max_size=0,
            )
            if len(header_value.encode("latin-1")) > self._cookie_limit(app):
                raise ValueError("Encrypted session cookie exceeds the configured size limit")
            # Don't issue a cookie that expired while a slow KMS call ran.
            if expires_at <= time.time() or (session._expires_at is not None and session._expires_at <= time.time()):
                if session.modified:
                    raise RuntimeError("Session expired during the request")
                operation.outcome = "invalid_cookie"
                return
            if generated_key:
                self._cache.put(key)
            response.headers.add("Set-Cookie", header_value)
            response.vary.add("Cookie")
            session._data_key = key
            session._expires_at = expires_at
            session._rotate_key = False
            session.new = False

    def regenerate(self, session: SessionMixin) -> None:
        """Use a new data key when the session is next saved.

        This does not invalidate previously issued cookie copies. Applications
        requiring revocation must use a server-side session interface.
        """
        if not isinstance(session, _CookieSession):
            raise TypeError("Expected a session created by this interface")
        if session._save_failed:
            raise RuntimeError("Cannot regenerate a failed session")
        if session._data_key is not None:
            session._rotate_key = True
            session.modified = True
