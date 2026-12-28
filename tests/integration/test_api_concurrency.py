"""Phase 2 integration tests: real Postgres + Redis concurrency flow.

Marked ``@pytest.mark.integration`` — requires Docker Compose
(``docker compose up -d``) and is excluded from the offline unit suite.

Verifies duplicate concurrent verifications with the same ``idempotency_key``
produce exactly one row in ``audit_runs``.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from redis.asyncio import from_url as redis_from_url

from proofgate.ledger.postgres import PsycopgConnectionAdapter, normalize_pg_dsn

API_BASE = os.getenv("PROOFGATE_API_BASE", "http://localhost:8000")
DATABASE_URL = normalize_pg_dsn(
    os.getenv("DATABASE_URL", "postgresql://proofgate:proofgate@localhost:5432/proofgate")
)
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")


@pytest.fixture(scope="module", autouse=True)
def _require_live_api():
    """Skip locally when the stack is down; in CI a missing stack stays a failure."""
    if os.getenv("CI"):
        return
    try:
        httpx.get(f"{API_BASE}/health", timeout=2.0, trust_env=False)
    except httpx.TransportError:
        pytest.skip(f"ProofGate API not reachable at {API_BASE}; run `docker compose up -d`")


def _valid_verify_body(request_id: str) -> dict[str, Any]:
    return {
        "request_id": request_id,
        "policy_id": "default_policies",
        "source_data": {
            "invoice_id": f"INV-{request_id}",
            "currency": "USD",
            "line_items": [
                {"sku": "SKU-101", "qty": 2, "unit_price": "150.00", "amount": "300.00"},
                {"sku": "SKU-205", "qty": 1, "unit_price": "120.50", "amount": "120.50"},
            ],
            "tax_rate": "0.10",
            "discount_amount": "20.50",
        },
        "ai_output": {
            "format": "json",
            "payload": {
                "cited_invoice_id": f"INV-{request_id}",
                "cited_skus": ["SKU-101", "SKU-205"],
                "subtotal": 420.50,
                "tax_amount": 42.05,
                "discount_amount": 20.50,
                "grand_total": 442.05,
            },
        },
    }


@pytest_asyncio.fixture
async def pg_conn():
    raw = await AsyncConnection.connect(DATABASE_URL, autocommit=True)
    adapter = PsycopgConnectionAdapter(raw)
    await adapter.execute(
        "DELETE FROM audit_runs WHERE request_id IN (%s, %s)",
        "req_integration_1",
        "req_integration_2",
    )
    yield adapter
    await raw.close()


@pytest_asyncio.fixture
async def redis_client():
    client = redis_from_url(REDIS_URL, decode_responses=True)
    yield client
    await client.aclose()


@pytest_asyncio.fixture(autouse=True)
async def flush_integration_keys(redis_client):
    """Clear pg:lock/* and pg:result/* keys so runs are hermetic."""
    for pattern in ("pg:lock:*", "pg:result:*"):
        keys = await redis_client.keys(pattern)
        if keys:
            await redis_client.delete(*keys)
    yield
    for pattern in ("pg:lock:*", "pg:result:*"):
        keys = await redis_client.keys(pattern)
        if keys:
            await redis_client.delete(*keys)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_concurrent_duplicate_verifies_produce_one_audit_row(pg_conn, redis_client):
    """10 concurrent identical POST /v1/verify -> exactly 1 audit_runs row."""
    body = _valid_verify_body("req_integration_1")

    async with httpx.AsyncClient(base_url=API_BASE, timeout=10.0, trust_env=False) as client:
        responses = await asyncio.gather(
            *[client.post("/v1/verify", json=body) for _ in range(10)]
        )

    statuses = sorted(r.status_code for r in responses)
    assert statuses[0] == 200
    assert all(s in (200, 409) for s in statuses)

    row = await pg_conn.fetchrow(
        "SELECT COUNT(*) AS cnt FROM audit_runs WHERE request_id = %s",
        "req_integration_1",
    )
    assert row is not None and row["cnt"] == 1


@pytest.mark.integration
@pytest.mark.asyncio
async def test_receipt_retrieval_and_ledger_roundtrip(pg_conn):
    """A successful verify is retrievable via GET /v1/receipts/{key}."""
    async with httpx.AsyncClient(base_url=API_BASE, timeout=10.0, trust_env=False) as client:
        resp = await client.post("/v1/verify", json=_valid_verify_body("req_integration_2"))
        assert resp.status_code == 200
        key = resp.json()["idempotency_key"]

        receipt = await client.get(f"/v1/receipts/{key}")
        assert receipt.status_code == 200
        assert receipt.json()["idempotency_key"] == key
        assert receipt.json()["status"] == "PASS"

    row = await pg_conn.fetchrow(
        "SELECT idempotency_key FROM audit_runs WHERE idempotency_key = %s",
        key,
    )
    assert row is not None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_health_endpoint_healthy():
    async with httpx.AsyncClient(base_url=API_BASE, timeout=10.0, trust_env=False) as client:
        resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"
