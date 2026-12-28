"""Integration tests for the pooled PostgreSQL ledger (needs only ``DATABASE_URL``)."""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from collections.abc import AsyncIterator
from typing import Any

import psycopg
import pytest
import pytest_asyncio
from psycopg_pool import AsyncConnectionPool

from proofgate import AIOutputInput, VerifyRequest, VerifyResponse, load_policy, verify
from proofgate.ledger.postgres import (
    PooledConnectionSource,
    PostgresLedger,
    load_migration_sql,
    normalize_pg_dsn,
)

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

DATABASE_URL = normalize_pg_dsn(
    os.getenv("DATABASE_URL", "postgresql://proofgate:proofgate@localhost:5432/proofgate")
)

# The ledger table as released before request_key existed.
LEGACY_DDL = """
CREATE TABLE audit_runs (
    id UUID PRIMARY KEY, idempotency_key CHAR(64) NOT NULL, request_id VARCHAR(64) NOT NULL,
    policy_id VARCHAR(128) NOT NULL, policy_version VARCHAR(32) NOT NULL,
    source_hash CHAR(64) NOT NULL, output_hash CHAR(64) NOT NULL, policy_hash CHAR(64) NOT NULL,
    status VARCHAR(24) NOT NULL, rules_checked INTEGER NOT NULL, blocking_failures INTEGER NOT NULL,
    warning_count INTEGER NOT NULL, repair_attempts INTEGER NOT NULL DEFAULT 0,
    latency_ms NUMERIC(10, 3) NOT NULL, receipt_signature CHAR(64) NOT NULL,
    ed25519_signature TEXT, prev_receipt_hash CHAR(64),
    verified_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE UNIQUE INDEX uq_audit_runs_idempotency ON audit_runs (idempotency_key);
"""


@pytest.fixture(scope="module")
def event_loop_policy() -> Any:
    # psycopg's async mode does not support the default Windows event loop.
    if sys.platform == "win32":
        return asyncio.WindowsSelectorEventLoopPolicy()
    return asyncio.DefaultEventLoopPolicy()


@pytest_asyncio.fixture
async def pool() -> AsyncIterator[AsyncConnectionPool]:
    """A pool confined to a throwaway schema, so real ledger rows are never touched."""
    try:
        admin = await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError:
        if os.getenv("CI"):
            raise
        pytest.skip("PostgreSQL not reachable; run `docker compose up -d`")
    schema = f"proofgate_test_{uuid.uuid4().hex}"
    await admin.execute(f"CREATE SCHEMA {schema}")
    test_pool = AsyncConnectionPool(
        DATABASE_URL,
        kwargs={"autocommit": True, "options": f"-c search_path={schema}", "application_name": schema},
        min_size=2,
        max_size=5,
        check=AsyncConnectionPool.check_connection,
        open=False,
    )
    try:
        await test_pool.open(wait=True, timeout=10)
        yield test_pool
    finally:
        await test_pool.close()
        await admin.execute(f"DROP SCHEMA {schema} CASCADE")
        await admin.close()


def _run(grand_total: float = 999) -> tuple[VerifyRequest, VerifyResponse]:
    req = VerifyRequest(
        request_id="req_pool",
        policy_id="default_policies",
        source_data={"line_items": [], "tax_rate": 0, "discount_amount": 0},
        ai_output=AIOutputInput(
            payload={"subtotal": 0, "tax_amount": 0, "discount_amount": 0, "grand_total": grand_total}
        ),
    )
    return req, verify(req, load_policy("config/default_policies.yaml"))


def _ledger(pool: AsyncConnectionPool) -> PostgresLedger:
    return PostgresLedger(PooledConnectionSource(pool), migration_sql=load_migration_sql())


async def _count(pool: AsyncConnectionPool, table: str) -> int:
    query = {"runs": "SELECT count(*) FROM audit_runs", "violations": "SELECT count(*) FROM claim_violations"}
    async with pool.connection() as conn:
        return (await (await conn.execute(query[table])).fetchone())[0]


async def test_same_payload_persists_once_per_request_key(pool):
    ledger = _ledger(pool)
    await ledger.ensure_schema()
    req, resp = _run()
    repair_key = "f" * 64
    await ledger.save_receipt(req, resp)
    await ledger.save_receipt(req, resp, request_key=repair_key)
    await ledger.save_receipt(req, resp, request_key=repair_key)

    assert await _count(pool, "runs") == 2
    assert await ledger.get_receipt_for_request(repair_key) is not None
    stored = await ledger.get_receipt(resp.idempotency_key)
    assert stored is not None and len(stored.violations) == len(resp.violations)


async def test_concurrent_saves_of_one_request_write_one_run(pool):
    ledger = _ledger(pool)
    await ledger.ensure_schema()
    req, resp = _run()
    await asyncio.gather(*[ledger.save_receipt(req, resp) for _ in range(20)])
    assert await _count(pool, "runs") == 1
    assert await _count(pool, "violations") == len(resp.violations)


async def test_ledger_recovers_after_its_connections_are_killed(pool):
    ledger = _ledger(pool)
    await ledger.ensure_schema()
    async with await psycopg.AsyncConnection.connect(DATABASE_URL, autocommit=True) as admin:
        killed = await admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name = %s",
            (pool.kwargs["application_name"],),
        )
        assert killed.rowcount >= 1

    req, resp = _run()
    await ledger.save_receipt(req, resp)
    assert await ledger.get_receipt(resp.idempotency_key) is not None


async def test_existing_ledger_is_upgraded_in_place(pool):
    _, resp = _run()
    async with pool.connection() as conn:
        await conn.execute(LEGACY_DDL)
        await conn.execute(
            """
            INSERT INTO audit_runs (id, idempotency_key, request_id, policy_id, policy_version,
                source_hash, output_hash, policy_hash, status, rules_checked, blocking_failures,
                warning_count, latency_ms, receipt_signature)
            VALUES (%s, %s, 'old', 'p', '1.0', %s, %s, %s, 'FAIL', 1, 1, 0, 1, %s)
            """,
            (uuid.uuid4(), resp.idempotency_key, *[resp.source_hash] * 4),
        )

    ledger = _ledger(pool)
    # Several replicas may start at once, and every restart re-runs the migration.
    await asyncio.gather(*[ledger.ensure_schema() for _ in range(4)])

    assert await ledger.get_receipt_for_request(resp.idempotency_key) is not None
    req, _ = _run()
    await ledger.save_receipt(req, resp, request_key="e" * 64)
    await ledger.ensure_schema()
    assert await _count(pool, "runs") == 2
