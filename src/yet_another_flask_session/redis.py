from __future__ import annotations

from redis import Redis

from ._session import _ServerSessionInterface


class RedisSessionInterface(_ServerSessionInterface):
    """Store Flask sessions in Redis using a caller-configured synchronous client."""

    def __init__(self, client: Redis, *, key_prefix: str = "session:") -> None:
        super().__init__(key_prefix=key_prefix)
        self._client = client

    def _load(self, key: str) -> bytes | None:
        data = self._client.get(key)
        if data is None:
            return None
        if isinstance(data, str):
            # Also support clients configured with decode_responses=True.
            return data.encode("utf-8")
        if not isinstance(data, bytes):
            raise TypeError("Expected Redis session data to be bytes or text")
        return data

    def _create(self, key: str, data: bytes, expires_at: int) -> bool:
        return bool(self._client.set(key, data, nx=True, exat=expires_at))

    def _update(self, key: str, data: bytes, expires_at: int) -> bool:
        # XX prevents a request from resurrecting an expired/deleted key.
        return bool(self._client.set(key, data, xx=True, exat=expires_at))

    def _refresh(self, key: str, expires_at: int) -> bool:
        return bool(self._client.expireat(key, expires_at))

    def _delete(self, key: str) -> bool:
        return bool(self._client.delete(key))
