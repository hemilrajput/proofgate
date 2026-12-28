"""PostgreSQL audit-ledger repository with parameterized queries only."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from importlib import resources
from typing import Any, Protocol, runtime_checkable
from uuid import UUID, uuid4

from proofgate.models import (
    ErrorCode,
    RuleViolation,
    Severity,
    VerificationStatus,
    VerificationSummary,
    VerifyRequest,
    VerifyResponse,
)


def load_migration_sql() -> str:
    """Read the ledger DDL shipped inside the installed package."""
    ddl = resources.files("proofgate.ledger") / "migrations" / "001_init_ledger.sql"
    return ddl.read_text(encoding="utf-8")


def normalize_pg_dsn(dsn: str) -> str:
    """Strip SQLAlchemy-style driver suffixes so libpq/psycopg3 connects directly."""
    if dsn.startswith("postgresql+psycopg://"):
        return "postgresql://" + dsn[len("postgresql+psycopg://"):]
    return dsn


class PsycopgConnectionAdapter:
    """Adapt psycopg3 AsyncConnection to ProofGate's PostgresConnection protocol."""

    def __init__(self, conn: Any) -> None:  # noqa: ANN401
        self._conn = conn

    async def execute(self, query: str, *params: Any) -> Any:  # noqa: ANN401
        return await self._conn.execute(query, params or None)

    async def fetchrow(self, query: str, *params: Any) -> dict[str, Any] | None:
        from psycopg.rows import dict_row

        async with self._conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(query, params or None)
            return await cur.fetchone()

    async def fetch(self, query: str, *params: Any) -> list[dict[str, Any]]:
        from psycopg.rows import dict_row

        async with self._conn.cursor(row_factory=dict_row) as cur:
            await cur.execute(query, params or None)
            return await cur.fetchall()

    def transaction(self) -> Any:  # noqa: ANN401
        return self._conn.transaction()


@runtime_checkable
class PostgresConnection(Protocol):
    """Minimal async Postgres connection protocol so fakes can be injected in tests."""

    async def execute(self, query: str, *params: Any) -> Any:  # noqa: ANN401
        ...

    async def fetchrow(self, query: str, *params: Any) -> Any | None:  # noqa: ANN401
        ...

    async def fetch(self, query: str, *params: Any) -> list[Any]:  # noqa: ANN401
        ...

    def transaction(self) -> Any:  # noqa: ANN401
        ...


# Sensitive field-name tokens whose claimed_value must be redacted before
# being written to the claim_violations audit trail (clean-room / PII safety).
PII_FIELD_TOKENS = frozenset({"email", "ssn", "phone", "token", "password", "secret"})


def _is_pii_field(claim_path: str) -> bool:
    lowered = claim_path.lower()
    return any(token in lowered for token in PII_FIELD_TOKENS)


def _redact_violation(violation: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a violation dict with PII values masked."""
    redacted = dict(violation)
    if _is_pii_field(str(redacted.get("claim_path", ""))):
        # Messages and expected values quote the raw data, so mask every free-text field.
        redacted["claimed_value"] = "[REDACTED]"
        if redacted.get("expected_value") is not None:
            redacted["expected_value"] = "[REDACTED]"
        redacted["delta"] = None
        redacted["message"] = "Violation on a redacted field"
    return redacted


@runtime_checkable
class ConnectionSource(Protocol):
    """Hands out a connection that its holder may use exclusively."""

    def connection(self) -> AbstractAsyncContextManager[PostgresConnection]:
        ...


class SharedConnectionSource:
    """Serialize callers over one connection, for embedding and tests.

    Without the lock, one caller's statements would run inside (and roll back
    with) another caller's transaction.
    """

    def __init__(self, conn: PostgresConnection) -> None:
        self._conn = conn
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[PostgresConnection]:
        async with self._lock:
            yield self._conn


class PooledConnectionSource:
    """Lend connections from a ``psycopg_pool.AsyncConnectionPool``."""

    def __init__(self, pool: Any) -> None:  # noqa: ANN401
        self._pool = pool

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[PostgresConnection]:
        async with self._pool.connection() as conn:
            yield PsycopgConnectionAdapter(conn)


class PostgresLedger:
    """Immutable audit trail: audit_runs + claim_violations, parameterized SQL only."""

    def __init__(self, source: ConnectionSource | PostgresConnection, migration_sql: str) -> None:
        self._source = (
            source if isinstance(source, ConnectionSource) else SharedConnectionSource(source)
        )
        self._migration_sql = migration_sql

    async def ensure_schema(self) -> None:
        """Run the DDL migration (split into statements) idempotently."""
        async with self._source.connection() as conn, conn.transaction():
            # Replicas starting together must not run the same DDL concurrently.
            await conn.execute("SELECT pg_advisory_xact_lock(7305102616)")
            for statement in self._split_statements(self._migration_sql):
                await conn.execute(statement)

    @staticmethod
    def _split_statements(sql: str) -> list[str]:
        statements: list[str] = []
        current: list[str] = []
        for line in sql.splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("--"):
                continue
            current.append(line)
            if stripped.rstrip().endswith(";"):
                block = "\n".join(current).strip()
                if block:
                    statements.append(block.rstrip(";").strip())
                current = []
        if current:
            block = "\n".join(current).strip()
            if block:
                statements.append(block)
        return statements

    async def save_receipt(
        self,
        req: VerifyRequest,
        resp: VerifyResponse,
        *,
        repair_attempts: int = 0,
        policy_version: str = "1.0",
        initial_violations: list[RuleViolation] | None = None,
        request_key: str | None = None,
    ) -> None:
        """Persist a verification run + violations in a single transaction.

        ``request_key`` identifies the run for replay and defaults to the
        receipt's idempotency key. Saving an existing request key is a no-op.
        """
        async with self._source.connection() as conn:
            await self._save_receipt_on(
                conn,
                req,
                resp,
                repair_attempts=repair_attempts,
                policy_version=policy_version,
                initial_violations=initial_violations,
                request_key=request_key or resp.idempotency_key,
            )

    @staticmethod
    async def _save_receipt_on(
        conn: PostgresConnection,
        req: VerifyRequest,
        resp: VerifyResponse,
        *,
        repair_attempts: int,
        policy_version: str,
        initial_violations: list[RuleViolation] | None,
        request_key: str,
    ) -> None:
        run_id = uuid4()
        # Idempotent replay: if this key is already durable, do nothing. The
        # INSERT below uses ON CONFLICT DO NOTHING, but the violation rows
        # reference the fresh run_id -- inserting them against an existing run
        # would violate the foreign key and abort the transaction.
        existing = await conn.fetchrow(
            "SELECT id FROM audit_runs WHERE request_key = %s",
            request_key,
        )
        if existing is not None:
            return
        if resp.status == VerificationStatus.REPAIRED and initial_violations:
            violation_records = [
                (_redact_violation(v.model_dump(mode="json")), True)
                for v in initial_violations
            ]
        else:
            violation_records = [
                (_redact_violation(v.model_dump(mode="json")), False)
                for v in resp.violations
            ]

        async with conn.transaction():
            await conn.execute(
                """
                INSERT INTO audit_runs (
                    id, idempotency_key, request_id, policy_id, policy_version,
                    source_hash, output_hash, policy_hash, status,
                    rules_checked, blocking_failures, warning_count,
                    repair_attempts, latency_ms, receipt_signature,
                    ed25519_signature, verified_at, request_key
                )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (request_key) DO NOTHING
                """,
                run_id,
                resp.idempotency_key,
                req.request_id,
                req.policy_id,
                policy_version,
                resp.source_hash,
                resp.output_hash,
                resp.policy_hash,
                resp.status.value,
                resp.summary.total_rules_checked,
                resp.summary.blocking_failures,
                resp.summary.warnings,
                repair_attempts,
                resp.latency_ms,
                resp.receipt_signature,
                resp.ed25519_signature,
                resp.verified_at,
                request_key,
            )

            # Another process may have inserted this key after the check above.
            # Its row wins; adding violations for our unused run_id would break
            # the foreign key.
            stored = await conn.fetchrow(
                "SELECT id FROM audit_runs WHERE request_key = %s",
                request_key,
            )
            if stored is None or stored["id"] != run_id:
                return

            for violation, was_repaired in violation_records:
                await conn.execute(
                    """
                    INSERT INTO claim_violations (
                        id, audit_run_id, invariant_id, severity, error_code,
                        claim_path, claimed_value, expected_value, delta, message, repaired
                    )
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    uuid4(),
                    run_id,
                    violation["invariant_id"],
                    violation["severity"],
                    violation["error_code"],
                    violation["claim_path"],
                    violation.get("claimed_value"),
                    violation.get("expected_value"),
                    violation.get("delta"),
                    violation["message"],
                    was_repaired,
                )

    async def get_receipt(self, idempotency_key: str) -> VerifyResponse | None:
        """Rehydrate the most recent receipt with this idempotency key, or None."""
        async with self._source.connection() as conn:
            row = await conn.fetchrow(
                """
                SELECT * FROM audit_runs
                WHERE idempotency_key = %s
                ORDER BY verified_at DESC
                LIMIT 1
                """,
                idempotency_key,
            )
            return None if row is None else await self._rehydrate(conn, row)

    async def get_receipt_for_request(self, request_key: str) -> VerifyResponse | None:
        """Rehydrate the receipt produced by one exact request, or None."""
        async with self._source.connection() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM audit_runs WHERE request_key = %s", request_key
            )
            return None if row is None else await self._rehydrate(conn, row)

    @staticmethod
    async def _rehydrate(conn: PostgresConnection, row: Any) -> VerifyResponse:  # noqa: ANN401
        run_id: UUID = row["id"]
        violation_rows = await conn.fetch(
            """
            SELECT invariant_id, severity, error_code, claim_path,
                   claimed_value, expected_value, delta, message
            FROM claim_violations
            WHERE audit_run_id = %s AND repaired = FALSE
            """,
            run_id,
        )

        violations: list[RuleViolation] = []
        for vrow in violation_rows:
            violations.append(
                RuleViolation(
                    invariant_id=vrow["invariant_id"],
                    severity=Severity(vrow["severity"]),
                    error_code=ErrorCode(vrow["error_code"]),
                    claim_path=vrow["claim_path"],
                    claimed_value=vrow.get("claimed_value"),
                    expected_value=vrow.get("expected_value"),
                    delta=vrow.get("delta"),
                    message=vrow["message"],
                )
            )

        return VerifyResponse(
            status=VerificationStatus(row["status"]),
            idempotency_key=row["idempotency_key"],
            source_hash=row["source_hash"],
            output_hash=row["output_hash"],
            policy_hash=row["policy_hash"],
            receipt_signature=row["receipt_signature"],
            ed25519_signature=row.get("ed25519_signature"),
            summary=VerificationSummary(
                total_rules_checked=row["rules_checked"],
                passed=max(0, row["rules_checked"] - row["blocking_failures"]),
                warnings=row["warning_count"],
                blocking_failures=row["blocking_failures"],
            ),
            violations=violations,
            latency_ms=float(row["latency_ms"]),
            verified_at=row["verified_at"],
        )

    async def ping(self) -> Any:  # noqa: ANN401
        async with self._source.connection() as conn:
            return await conn.execute("SELECT 1")
