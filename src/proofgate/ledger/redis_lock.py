"""ProofGate distributed concurrency and result-cache layer (Redis)."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable

from pydantic import ValidationError

from proofgate.models import VerifyResponse

# Lua compare-and-delete: only the worker that owns the lock may delete it.
# This prevents an expired lock from deleting another worker's active mutex.
RELEASE_LOCK_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
"""

LOCK_TTL_MS = 15000
CACHE_TTL_SECONDS = 3600


@runtime_checkable
class RedisClient(Protocol):
    """Minimal async Redis client protocol so fakes can be injected in tests."""

    async def set(self, name: str, value: Any, *, px: int | None = None, nx: bool = False, ex: int | None = None) -> Any:  # noqa: ANN401
        ...

    async def get(self, name: str) -> Any:  # noqa: ANN401
        ...

    async def delete(self, *names: str) -> int:
        ...

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> int:  # noqa: ANN401
        ...

    async def ping(self) -> Any:  # noqa: ANN401
        ...


class RedisCoordinator:
    """Atomic NX PX distributed mutex + JSON result cache backed by Redis."""

    def __init__(self, client: RedisClient) -> None:
        self._client = client

    @staticmethod
    def _lock_key(idempotency_key: str) -> str:
        return f"pg:lock:{idempotency_key}"

    @staticmethod
    def _cache_key(idempotency_key: str) -> str:
        return f"pg:result:{idempotency_key}"

    async def acquire_lock(
        self,
        idempotency_key: str,
        worker_id: str,
        *,
        ttl_ms: int = LOCK_TTL_MS,
    ) -> bool:
        """SET key worker_id NX PX ttl_ms. Returns True only when acquired."""
        result = await self._client.set(
            self._lock_key(idempotency_key),
            worker_id,
            px=ttl_ms,
            nx=True,
        )
        return bool(result)

    async def release_lock(self, idempotency_key: str, worker_id: str) -> int:
        """Lua compare-and-delete so an expired lock never deletes another worker's lock."""
        return await self._client.eval(
            RELEASE_LOCK_LOCK_LUA,
            1,
            self._lock_key(idempotency_key),
            worker_id,
        )

    async def get_cached_receipt(self, idempotency_key: str) -> VerifyResponse | None:
        """Return a cached receipt, treating corrupted cache entries as misses."""
        raw = await self._client.get(self._cache_key(idempotency_key))
        if raw is None:
            return None
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8")
        try:
            return VerifyResponse.model_validate_json(raw)
        except ValidationError:
            # A stale/corrupted cache entry must never fail the request:
            # fall through to the durable Postgres ledger instead.
            return None

    async def set_cached_receipt(
        self,
        idempotency_key: str,
        resp: VerifyResponse,
        *,
        ttl_seconds: int = CACHE_TTL_SECONDS,
    ) -> None:
        await self._client.set(
            self._cache_key(idempotency_key),
            resp.model_dump_json(),
            ex=ttl_seconds,
        )

    async def ping(self) -> Any:  # noqa: ANN401
        return await self._client.ping()
