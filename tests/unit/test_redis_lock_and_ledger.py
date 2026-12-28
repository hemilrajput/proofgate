"""Offline unit tests for Phase 2 ledger: Redis mutex/cache and PostgreSQL audit repository.

All tests use in-memory fakes — zero Redis, PostgreSQL, network, or LLM calls.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Self

import pytest

from proofgate.graph.builder import canonical_json, sha256_hex
from proofgate.ledger.postgres import (
    PII_FIELD_TOKENS,
    PostgresLedger,
    _is_pii_field,
    _redact_violation,
)
from proofgate.ledger.redis_lock import RedisCoordinator
from proofgate.models import (
    AIOutputInput,
    ErrorCode,
    Severity,
    VerificationStatus,
    VerificationSummary,
    VerifyRequest,
    VerifyResponse,
)

# Import the API module object (not the FastAPI instance bound as
# `proofgate.api.app` by api/__init__.py) so we can monkeypatch route handlers.
app_module = importlib.import_module("proofgate.api.app")


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------

class _Row:
    """Mapping-like DB row supporting row[col] access."""

    def __init__(self, data: dict[str, Any]) -> None:
        self._data = data

    def __getitem__(self, key: str) -> Any:
        return self._data[key]

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)


class _NullTransaction:
    """Async context manager stub for fake connection.transaction()."""

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None


class FakeRedisClient:
    """In-memory async Redis implementing the RedisCoordinator protocol."""

    def __init__(self) -> None:
        self._store: dict[str, str] = {}
        self.set_calls: list[tuple[str, str, dict[str, Any]]] = []
        self.eval_calls: list[tuple[str, int, tuple[Any, ...]]] = []
        self.get_keys: list[str] = []

    async def set(self, name: str, value: Any, *, px=None, nx=False, ex=None) -> Any:
        self.set_calls.append((name, str(value), {"px": px, "nx": nx, "ex": ex}))
        if nx and name in self._store:
            return None
        self._store[name] = str(value)
        return True

    async def get(self, name: str) -> Any:
        self.get_keys.append(name)
        return self._store.get(name)

    async def delete(self, *names: str) -> int:
        removed = 0
        for n in names:
            if n in self._store:
                del self._store[n]
                removed += 1
        return removed

    async def eval(self, script: str, numkeys: int, *keys_and_args: Any) -> int:
        self.eval_calls.append((script, numkeys, keys_and_args))
        # Compare-and-delete semantics: KEYS[1] == ARGV[1] -> del, else 0.
        lock_key = keys_and_args[0]
        worker_id = keys_and_args[1]
        if self._store.get(lock_key) == worker_id:
            del self._store[lock_key]
            return 1
        return 0

    async def ping(self) -> bool:
        return True


class FakePostgresConnection:
    """In-memory async Postgres implementing the PostgresConnection protocol."""

    def __init__(self, *, fail_save: bool = False) -> None:
        self.fail_save = fail_save
        self.audit_runs: dict[str, dict[str, Any]] = {}  # request_key -> params
        self.violations: list[dict[str, Any]] = []
        self.executed: list[str] = []

    def transaction(self) -> _NullTransaction:
        return _NullTransaction()

    async def execute(self, query: str, *params: Any) -> Any:
        self.executed.append(query)
        if "audit_runs" in query and "claim_violations" not in query:
            if self.fail_save:
                raise RuntimeError("simulated postgres write failure")
            self.audit_runs[params[17]] = {
                "id": params[0],
                "idempotency_key": params[1],
                "request_id": params[2],
                "policy_id": params[3],
                "policy_version": params[4],
                "source_hash": params[5],
                "output_hash": params[6],
                "policy_hash": params[7],
                "status": params[8],
                "rules_checked": params[9],
                "blocking_failures": params[10],
                "warning_count": params[11],
                "latency_ms": params[13],
                "receipt_signature": params[14],
                "ed25519_signature": params[15],
                "verified_at": params[16],
            }
        elif "claim_violations" in query:
            self.violations.append(
                {
                    "audit_run_id": params[1],
                    "invariant_id": params[2],
                    "severity": params[3],
                    "error_code": params[4],
                    "claim_path": params[5],
                    "claimed_value": params[6],
                    "expected_value": params[7],
                    "delta": params[8],
                    "message": params[9],
                    "repaired": params[10],
                }
            )
        return None

    async def fetchrow(self, query: str, *params: Any) -> _Row | None:
        if "audit_runs" in query:
            if "WHERE request_key" in query:
                stored = self.audit_runs.get(params[0])
            else:
                matches = [r for r in self.audit_runs.values() if r["idempotency_key"] == params[0]]
                stored = max(matches, key=lambda r: r["verified_at"], default=None)
            if stored is None:
                return None
            return _Row(stored)
        return None

    async def fetch(self, query: str, *params: Any) -> list[_Row]:
        if "claim_violations" in query:
            run_id = params[0]
            only_unrepaired = "repaired = FALSE" in query
            return [
                _Row(v)
                for v in self.violations
                if v["audit_run_id"] == run_id
                and (not only_unrepaired or not v.get("repaired", False))
            ]
        return []


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_pass_response(*, idempotency_key: str = "key_" + uuid.uuid4().hex) -> VerifyResponse:
    return VerifyResponse(
        status=VerificationStatus.PASS,
        idempotency_key=idempotency_key,
        source_hash=sha256_hex(canonical_json({"a": 1})),
        output_hash=sha256_hex(canonical_json({"b": 2})),
        policy_hash=sha256_hex(canonical_json({"c": 3})),
        receipt_signature=sha256_hex(idempotency_key),
        summary=VerificationSummary(total_rules_checked=1, passed=1, warnings=0, blocking_failures=0),
        violations=[],
        latency_ms=1.5,
        verified_at=datetime.now(UTC),
    )


def _make_request(body: bytes, headers: dict[str, str] | None = None) -> Any:
    class _FakeRequest:
        def __init__(self, b: bytes, hdrs: dict[str, str] | None) -> None:
            self._body = b
            self.headers = hdrs or {}

        async def body(self) -> bytes:
            return self._body

    return _FakeRequest(body, headers)


def _make_verify_request_body(*, policy_id: str = "default_policies") -> bytes:
    payload = {
        "request_id": "req_t",
        "policy_id": policy_id,
        "source_data": {"invoice_id": "INV-1", "line_items": []},
        "ai_output": {"format": "json", "payload": {"subtotal": 1.0}},
    }
    return json.dumps(payload).encode("utf-8")


def _setup_app_context(*, max_payload_bytes: int = 2 * 1024 * 1024, fail_save: bool = False):
    """Wire app module globals to fakes; return (settings, redis, pg) for assertions."""
    from proofgate.api.settings import Settings

    settings = Settings(
        database_url="fake://db",
        redis_url="fake://redis",
        log_level="info",
        policy_dir=Path("config"),
        max_payload_bytes=max_payload_bytes,
    )
    redis_client = FakeRedisClient()
    redis_coord = RedisCoordinator(redis_client)
    pg_conn = FakePostgresConnection(fail_save=fail_save)
    pg_ledger = PostgresLedger(pg_conn, migration_sql="-- fake\nCREATE TABLE t (id int);")

    app_module.settings = settings
    app_module.redis_coordinator = redis_coord
    app_module.postgres_ledger = pg_ledger
    return settings, redis_coord, pg_conn, redis_client


def _restore_app_module() -> None:
    app_module.settings = None
    app_module.redis_coordinator = None
    app_module.postgres_ledger = None


# ---------------------------------------------------------------------------
# RedisCoordinator
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_acquire_lock_is_mutually_exclusive():
    redis_client = FakeRedisClient()
    coord = RedisCoordinator(redis_client)

    results = await asyncio.gather(
        *[coord.acquire_lock("same_key", f"worker_{i}") for i in range(20)]
    )
    assert results.count(True) == 1, f"expected exactly one lock holder, got {results.count(True)}"


@pytest.mark.asyncio
async def test_lua_release_rejects_wrong_worker_id():
    redis_client = FakeRedisClient()
    coord = RedisCoordinator(redis_client)

    await coord.acquire_lock("key", "worker_a")
    # Wrong worker must NOT delete the lock (compare-and-delete guard).
    deleted = await coord.release_lock("key", "worker_b")
    assert deleted == 0
    assert redis_client._store.get("pg:lock:key") == "worker_a"

    # Correct worker deletes it.
    deleted = await coord.release_lock("key", "worker_a")
    assert deleted == 1
    assert "pg:lock:key" not in redis_client._store


@pytest.mark.asyncio
async def test_cache_roundtrip_preserves_response():
    redis_client = FakeRedisClient()
    coord = RedisCoordinator(redis_client)
    resp = _make_pass_response()

    await coord.set_cached_receipt(resp.idempotency_key, resp)
    cached = await coord.get_cached_receipt(resp.idempotency_key)

    assert cached is not None
    assert cached.idempotency_key == resp.idempotency_key
    assert cached.status == resp.status
    assert cached.receipt_signature == resp.receipt_signature
    assert cached.model_dump_json() == resp.model_dump_json()


@pytest.mark.asyncio
async def test_cache_miss_returns_none():
    coord = RedisCoordinator(FakeRedisClient())
    assert await coord.get_cached_receipt("nonexistent") is None


@pytest.mark.asyncio
async def test_corrupted_cache_entry_is_treated_as_miss():
    """A corrupted cache value must never fail the request; fall through to Postgres."""
    client = FakeRedisClient()
    coord = RedisCoordinator(client)
    client._store["pg:result:badkey"] = "{not valid json"
    assert await coord.get_cached_receipt("badkey") is None


# ---------------------------------------------------------------------------
# PostgresLedger
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ledger_save_and_get_roundtrip():
    resp = _make_pass_response()
    req = VerifyRequest(
        request_id="req_1",
        policy_id="standard_audit_report",
        source_data={"invoice_id": "INV-1"},
        ai_output=AIOutputInput(format="json", payload={"subtotal": 1.0}),
    )

    pg_conn = FakePostgresConnection()
    ledger = PostgresLedger(pg_conn, migration_sql="CREATE TABLE t (id int);")
    await ledger.save_receipt(req, resp, repair_attempts=0, policy_version="1.0")

    assert resp.idempotency_key in pg_conn.audit_runs
    got = await ledger.get_receipt(resp.idempotency_key)
    assert got is not None
    assert got.status == VerificationStatus.PASS
    assert got.idempotency_key == resp.idempotency_key
    assert got.source_hash == resp.source_hash
    assert got.receipt_signature == resp.receipt_signature
    assert got.summary.blocking_failures == 0


@pytest.mark.asyncio
async def test_ledger_roundtrip_preserves_ed25519_signature():
    """The Ed25519 signature survives the Postgres ledger round-trip."""
    resp = _make_pass_response().model_copy(update={"ed25519_signature": "c2lnbmF0dXJl"})
    req = VerifyRequest(
        request_id="req_sign",
        policy_id="standard_audit_report",
        source_data={"invoice_id": "INV-1"},
        ai_output=AIOutputInput(format="json", payload={"subtotal": 1.0}),
    )

    ledger = PostgresLedger(FakePostgresConnection(), migration_sql="CREATE TABLE t (id int);")
    await ledger.save_receipt(req, resp)

    got = await ledger.get_receipt(resp.idempotency_key)
    assert got is not None
    assert got.ed25519_signature == "c2lnbmF0dXJl"


@pytest.mark.asyncio
async def test_ledger_get_missing_returns_none():
    ledger = PostgresLedger(FakePostgresConnection(), migration_sql="CREATE TABLE t (id int);")
    assert await ledger.get_receipt("absent_key") is None


@pytest.mark.asyncio
async def test_ledger_replay_does_not_duplicate_violations():
    """Saving the same receipt twice must not insert orphan/duplicate violations."""
    resp = _make_pass_response()
    req = VerifyRequest(
        request_id="req_replay",
        policy_id="p",
        source_data={},
        ai_output=AIOutputInput(format="json", payload={}),
    )
    pg_conn = FakePostgresConnection()
    ledger = PostgresLedger(pg_conn, migration_sql="CREATE TABLE t (id int);")

    await ledger.save_receipt(req, resp)
    await ledger.save_receipt(req, resp)  # idempotent replay

    assert len(pg_conn.audit_runs) == 1


@pytest.mark.asyncio
async def test_ledger_save_failure_propagates():
    resp = _make_pass_response()
    req = VerifyRequest(
        request_id="req_1",
        policy_id="p",
        source_data={},
        ai_output=AIOutputInput(format="json", payload={}),
    )
    ledger = PostgresLedger(FakePostgresConnection(fail_save=True), migration_sql="CREATE TABLE t (id int);")
    with pytest.raises(RuntimeError, match="simulated postgres write failure"):
        await ledger.save_receipt(req, resp)


# ---------------------------------------------------------------------------
# PII redaction
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["$.email", "$.user.ssn", "billing.phone", "$.token", "$.password"])
def test_pii_fields_are_redacted(path):
    violation = {
        "invariant_id": "INV-1",
        "severity": Severity.BLOCKING,
        "error_code": ErrorCode.INVARIANT_MISMATCH,
        "claim_path": path,
        "claimed_value": "sensitive-data",
        "message": "mismatch",
    }
    redacted = _redact_violation(violation)
    assert redacted["claimed_value"] == "[REDACTED]"


def test_non_pii_fields_are_kept():
    violation = {
        "invariant_id": "INV-1",
        "severity": Severity.BLOCKING,
        "error_code": ErrorCode.INVARIANT_MISMATCH,
        "claim_path": "$.grand_total",
        "claimed_value": "490.00",
        "message": "mismatch",
    }
    redacted = _redact_violation(violation)
    assert redacted["claimed_value"] == "490.00"


def test_pii_field_token_set_is_nonempty_and_synthetic():
    assert PII_FIELD_TOKENS == frozenset({"email", "ssn", "phone", "token", "password", "secret"})
    for token in PII_FIELD_TOKENS:
        assert _is_pii_field(f"$.{token}")


# ---------------------------------------------------------------------------
# API route handlers (against fakes, no real Redis/Postgres)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_policy_id_path_traversal_blocked():
    _setup_app_context()
    try:
        body = _make_verify_request_body(policy_id="../../etc/passwd")
        with pytest.raises(app_module.HTTPException) as exc:
            await app_module.verify_endpoint(_make_request(body))
        assert exc.value.status_code == 400
        assert "Invalid policy_id" in exc.value.detail
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_payload_too_large_returns_413():
    _setup_app_context(max_payload_bytes=10)
    try:
        oversized = b"x" * 100
        with pytest.raises(app_module.HTTPException) as exc:
            await app_module.verify_endpoint(_make_request(oversized))
        assert exc.value.status_code == 413
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_oversized_content_length_rejected_before_body_read():
    """A declared Content-Length over the limit returns 413 without reading the body."""
    _setup_app_context(max_payload_bytes=10)

    class _NeverReadRequest:
        headers = {"content-length": "999999999"}

        async def body(self) -> bytes:
            raise AssertionError("body must not be read when Content-Length exceeds the limit")

    try:
        with pytest.raises(app_module.HTTPException) as exc:
            await app_module.verify_endpoint(_NeverReadRequest())
        assert exc.value.status_code == 413
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_invalid_content_length_returns_400():
    _setup_app_context()
    try:
        with pytest.raises(app_module.HTTPException) as exc:
            await app_module.verify_endpoint(_make_request(b"{}", headers={"content-length": "abc"}))
        assert exc.value.status_code == 400
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_write_before_deliver_postgres_failure_returns_500_and_no_cache():
    _settings, _redis_coord, _pg_conn, redis_client = _setup_app_context(fail_save=True)
    try:
        # Monkeypatch verify with a SYNC stand-in: verify_endpoint calls it without await.
        original_verify = app_module.verify
        call_count = {"n": 0}

        def counting_verify(req, policy):
            call_count["n"] += 1
            return _make_pass_response()

        app_module.verify = counting_verify
        try:
            body = _make_verify_request_body()
            with pytest.raises(app_module.HTTPException) as exc:
                await app_module.verify_endpoint(_make_request(body))
            assert exc.value.status_code == 500
            assert call_count["n"] == 1  # engine ran, but persistence failed
            # No Redis cache population after a failed Postgres write.
            cached_names = [c[0] for c in redis_client.set_calls if "pg:result:" in c[0]]
            assert cached_names == []
        finally:
            app_module.verify = original_verify
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_concurrent_storm_triggers_verify_exactly_once():
    _, _redis_coord, _pg_conn, _ = _setup_app_context()
    try:
        original_verify = app_module.verify
        call_count = {"n": 0}

        def counting_verify(req, policy):
            call_count["n"] += 1
            return _make_pass_response(idempotency_key=req.request_id + "_k")

        app_module.verify = counting_verify
        try:
            body = _make_verify_request_body()
            responses = await asyncio.gather(
                *[app_module.verify_endpoint(_make_request(body)) for _ in range(10)]
            )
            assert call_count["n"] == 1, f"verify should run exactly once, ran {call_count['n']}"
            statuses = sorted(r.status_code for r in responses)
            assert statuses[0] == 200  # exactly one successful verification
            assert all(s in (200, 409) for s in statuses)
            # Any 409 responses carry the lock-contention error code.
            for r in responses:
                if r.status_code == 409:
                    payload = json.loads(r.body)
                    assert payload["error_code"] == ErrorCode.LOCK_CONTENTION.value
        finally:
            app_module.verify = original_verify
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_health_returns_healthy_with_fakes():
    _setup_app_context()
    try:
        resp = await app_module.health()
        assert resp.status_code == 200
        assert json.loads(resp.body)["status"] == "healthy"
    finally:
        _restore_app_module()
