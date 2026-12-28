"""ProofGate Phase 2 FastAPI verification service with Redis locks and PostgreSQL ledger.

Endpoints (see technical specification section 5):
  POST   /v1/verify       - deterministic verification + optional repair (Phase 3)
  GET    /v1/receipts/{idempotency_key} - retrieve stored audit receipt
  POST   /v1/policies/validate - dry-run compile & security-validate a YAML policy
  GET    /health          - liveness + Redis/PostgreSQL connectivity
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import redis.asyncio as redis_async
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from psycopg_pool import AsyncConnectionPool

from proofgate import (
    AIOutputInput,
    ErrorCode,
    FakeRepairProvider,
    PolicySecurityError,
    PolicySyntaxError,
    RepairConfig,
    SurgicalRepairGraph,
    VerificationPolicy,
    VerifyRequest,
    load_policy,
    load_policy_from_dict,
    verify,
)
from proofgate.api.settings import Settings
from proofgate.crypto import sign_receipt_ed25519, validate_signing_key
from proofgate.errors import PolicyNotFoundError, VerificationEvaluationError
from proofgate.graph.builder import canonical_json, sha256_hex
from proofgate.ledger.postgres import (
    PooledConnectionSource,
    PostgresLedger,
    load_migration_sql,
    normalize_pg_dsn,
)
from proofgate.ledger.redis_lock import LOCK_TTL_MS, RedisCoordinator
from proofgate.models import VerificationStatus, VerifyResponse
from proofgate.repair.provider import (
    AnthropicProvider,
    GeminiProvider,
    LLMProvider,
    OpenAICompatibleProvider,
)

# --- security constants -----------------------------------------------------

POLICY_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
IDEMPOTENCY_KEY_RE = re.compile(r"^[0-9a-f]{64}$")

# Lock TTL for repair-enabled requests: LLM round-trips can exceed the
# default 15s mutex TTL, and an expired lock would let a duplicate worker in.
REPAIR_LOCK_TTL_MS = 120_000

# Fail a request quickly while PostgreSQL is down instead of queueing on the pool.
PG_POOL_TIMEOUT_SECONDS = 5.0
PG_STARTUP_TIMEOUT_SECONDS = 30.0
PG_CONNECT_TIMEOUT_SECONDS = 3

# --- module-level service handles (populated in lifespan) -------------------

settings: Settings | None = None
redis_coordinator: RedisCoordinator | None = None
postgres_ledger: PostgresLedger | None = None
repair_provider: LLMProvider | None = None
signing_private_key_pem: bytes | None = None
_redis_client: Any = None
_pg_pool: Any = None


def _build_repair_provider() -> LLMProvider:
    """Build the LLM repair provider from environment variables.

    Defaults to ``FakeRepairProvider`` so repair works end-to-end without any
    API keys; set ``REPAIR_PROVIDER=openai|anthropic|gemini`` to use a real
    vendor (credential read from the matching ``*_API_KEY`` env var).
    """
    provider_name = os.getenv("REPAIR_PROVIDER", "fake").lower()
    if provider_name == "fake":
        return FakeRepairProvider()
    if provider_name == "openai":
        return OpenAICompatibleProvider(
            api_key=os.getenv("OPENAI_API_KEY"),
            base_url=os.getenv("OPENAI_BASE_URL"),
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        )
    if provider_name == "anthropic":
        return AnthropicProvider(
            api_key=os.getenv("ANTHROPIC_API_KEY"),
            model=os.getenv("ANTHROPIC_MODEL", "claude-3-haiku-20240307"),
        )
    if provider_name == "gemini":
        return GeminiProvider(
            api_key=os.getenv("GEMINI_API_KEY"),
            model=os.getenv("GEMINI_MODEL", "gemini-1.5-flash"),
        )
    # A typo must stop startup: silently using the fake provider would make
    # every production repair fail with no visible cause.
    raise ValueError(
        f"Unknown REPAIR_PROVIDER '{provider_name}'; expected fake, openai, anthropic, or gemini"
    )


def _load_signing_key() -> bytes | None:
    """Load the Ed25519 signing private key from the environment.

    Reads ``PG_SIGNING_PRIVATE_KEY_PEM`` (raw PEM bytes) or
    ``PG_SIGNING_PRIVATE_KEY_PATH`` (path to a PEM file). Returns ``None`` when
    neither is configured, in which case receipts carry only the unkeyed
    SHA-256 ``receipt_signature``. A configured-but-unreadable key file is a
    hard error: silently emitting unsigned receipts would be worse.
    """
    pem = os.getenv("PG_SIGNING_PRIVATE_KEY_PEM")
    if pem:
        return pem.encode("utf-8")
    path = os.getenv("PG_SIGNING_PRIVATE_KEY_PATH")
    if path:
        return Path(path).read_bytes()
    return None


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global settings, redis_coordinator, postgres_ledger, repair_provider
    global signing_private_key_pem, _redis_client, _pg_pool
    settings = Settings.from_env()

    # Validate configuration before opening connections that would need cleanup.
    repair_provider = _build_repair_provider()
    signing_private_key_pem = _load_signing_key()
    if signing_private_key_pem is not None:
        # Fail fast on a malformed key rather than 500ing every request.
        validate_signing_key(signing_private_key_pem)

    _redis_client = redis_async.from_url(settings.redis_url, decode_responses=True)
    redis_coordinator = RedisCoordinator(_redis_client)

    _pg_pool = AsyncConnectionPool(
        normalize_pg_dsn(settings.database_url),
        # An unanswered connect blocks a pool worker for over two minutes by default,
        # which would keep the ledger down long after the database is back.
        kwargs={"autocommit": True, "connect_timeout": PG_CONNECT_TIMEOUT_SECONDS},
        min_size=1,
        max_size=settings.pg_pool_max_size,
        timeout=PG_POOL_TIMEOUT_SECONDS,
        # The default backs off for minutes; giving up early lets the next
        # request start a fresh attempt instead of waiting out the delay.
        reconnect_timeout=PG_POOL_TIMEOUT_SECONDS,
        # Probe before lending, so connections killed by a PostgreSQL restart
        # are replaced instead of failing every later request.
        check=AsyncConnectionPool.check_connection,
        open=False,
    )
    postgres_ledger = PostgresLedger(
        PooledConnectionSource(_pg_pool), migration_sql=load_migration_sql()
    )

    try:
        await _pg_pool.open(wait=True, timeout=PG_STARTUP_TIMEOUT_SECONDS)
        await postgres_ledger.ensure_schema()
        yield
    finally:
        if _pg_pool is not None:
            await _pg_pool.close()
        if _redis_client is not None:
            await _redis_client.aclose()


app = FastAPI(title="ProofGate", version="0.1.0", lifespan=lifespan)


def _require_services() -> None:
    if settings is None or redis_coordinator is None or postgres_ledger is None:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Service initializing")


def _request_key(idempotency_key: str, repair: RepairConfig) -> str:
    """Identify a request for replay and locking.

    Repair settings change the outcome, so they must change the key: otherwise a
    stored verify-only FAIL would be replayed forever once repair is enabled.
    Verify-only requests keep the plain key, matching rows written before this.
    """
    if not repair.enabled:
        return idempotency_key
    return sha256_hex(f"{idempotency_key}:{canonical_json(repair.model_dump(mode='json'))}")


def _receipt_cache_key(idempotency_key: str) -> str:
    """Cache key for receipt lookups, kept apart from request replay entries."""
    return f"receipt:{idempotency_key}"


async def _find_replay(request_key: str) -> VerifyResponse | None:
    """Look up a finished request in Redis, then PostgreSQL (re-warming the cache)."""
    cached = await redis_coordinator.get_cached_receipt(request_key)  # type: ignore[union-attr]
    if cached is not None:
        return cached
    existing = await postgres_ledger.get_receipt_for_request(request_key)  # type: ignore[union-attr]
    if existing is not None:
        await redis_coordinator.set_cached_receipt(request_key, existing)  # type: ignore[union-attr]
    return existing


@app.post("/v1/verify")
async def verify_endpoint(request: Request) -> JSONResponse:
    _require_services()

    # 1. Max payload size guard (2 MB -> HTTP 413). Reject on the declared
    #    Content-Length before reading the body so oversized requests never
    #    get fully buffered in memory; re-check the actual length afterwards
    #    since the header can lie.
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid Content-Length header"
            ) from exc
        if declared > settings.max_payload_bytes:  # type: ignore[union-attr]
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Request entity too large"
            )

    body = await request.body()
    if len(body) > settings.max_payload_bytes:  # type: ignore[union-attr]
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Request entity too large")

    # 2. Parse request body.
    try:
        payload: dict[str, Any] = json.loads(body)
    except (ValueError, RecursionError) as exc:  # bad UTF-8, oversized ints, deep nesting
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Invalid JSON body") from exc

    try:
        request_id = str(payload["request_id"])
        policy_id = str(payload["policy_id"])
        source_data = payload["source_data"]
        ai_output_raw = payload["ai_output"]
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Missing required field: {exc}",
        ) from exc

    # 3. Path-traversal guard on policy_id: allow alphanumeric/underscore/hyphen only.
    if not POLICY_ID_RE.match(policy_id):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid policy_id")

    policy_path = settings.policy_dir / f"{policy_id}.yaml"  # type: ignore[union-attr]
    try:
        policy: VerificationPolicy = load_policy(str(policy_path))
    except PolicyNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Policy not found: {policy_id}") from exc
    except (PolicySyntaxError, PolicySecurityError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    # 4. Build validated VerifyRequest.
    try:
        ai_output = AIOutputInput.model_validate(ai_output_raw)
        repair_cfg = RepairConfig.model_validate(payload.get("repair") or {})
        verify_req = VerifyRequest(
            request_id=request_id,
            policy_id=policy_id,
            source_data=source_data,
            ai_output=ai_output,
            repair=repair_cfg,
        )
    except Exception as exc:  # pydantic ValidationError or ValueError
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    # 5. Deterministic idempotency key (computed before any side effects).
    source_hash = sha256_hex(canonical_json(source_data))
    output_hash = sha256_hex(canonical_json(ai_output.payload))
    policy_hash = policy.policy_hash or sha256_hex(
        canonical_json(policy.model_dump(exclude={"policy_hash"}, mode="json"))
    )
    request_key = _request_key(
        sha256_hex(f"{source_hash}:{output_hash}:{policy_hash}"), verify_req.repair
    )

    # 6-7. Idempotent replay from Redis or PostgreSQL (no repair LLM re-invocation).
    stored = await _find_replay(request_key)
    if stored is not None:
        return JSONResponse(content=json.loads(stored.model_dump_json()))

    # 8. Acquire Redis distributed mutex. Repair requests call an LLM and can
    #    easily outlive the default 15s lock TTL, so use a longer TTL there;
    #    the Lua compare-and-delete release keeps a longer TTL safe.
    worker_id = str(uuid.uuid4())
    lock_ttl_ms = REPAIR_LOCK_TTL_MS if verify_req.repair.enabled else LOCK_TTL_MS
    acquired = await redis_coordinator.acquire_lock(  # type: ignore[union-attr]
        request_key, worker_id, ttl_ms=lock_ttl_ms
    )
    if not acquired:
        return JSONResponse(
            status_code=status.HTTP_409_CONFLICT,
            content={
                "status": VerificationStatus.IN_PROGRESS_LOCKED.value,
                "error_code": ErrorCode.LOCK_CONTENTION.value,
                "message": "Verification already in progress for this identical payload",
                "retry_after": 1,
            },
            headers={"Retry-After": "1"},
        )

    try:
        # Another worker may have finished between the lookup above and the lock.
        stored = await _find_replay(request_key)
        if stored is not None:
            return JSONResponse(content=json.loads(stored.model_dump_json()))

        # 9. Run verification engine (or bounded surgical repair when requested).
        repair_attempts = 0
        initial_violations = None
        if verify_req.repair.enabled:
            repair_graph = SurgicalRepairGraph(verify_req, policy, repair_provider)
            resp = await repair_graph.run()
            repair_attempts = repair_graph.attempts
            initial_violations = repair_graph.initial_violations
        else:
            # CPU-bound: a large payload must not stall other requests.
            resp = await asyncio.to_thread(verify, verify_req, policy)

        # 9b. Sign the receipt with Ed25519 when a signing key is configured,
        #     so the receipt carries a keyed signature (not just the unkeyed
        #     SHA-256 receipt_signature anyone can recompute).
        if signing_private_key_pem is not None:
            resp = resp.model_copy(
                update={
                    "ed25519_signature": sign_receipt_ed25519(
                        resp, signing_private_key_pem
                    )
                }
            )

        # 10. Write-before-deliver: persist to PostgreSQL BEFORE emitting PASS/FAIL/REPAIRED.
        await postgres_ledger.save_receipt(  # type: ignore[union-attr]
            verify_req,
            resp,
            repair_attempts=repair_attempts,
            policy_version=policy.policy_version,
            initial_violations=initial_violations,
            # A REPAIRED receipt is keyed by its repaired payload; the ledger holds
            # no repaired_output, so it must not be replayed for the broken one.
            request_key=_request_key(resp.idempotency_key, verify_req.repair),
        )

        # 11. Warm the Redis cache only after the durable Postgres commit.
        #     One entry replays identical requests; the other serves
        #     GET /v1/receipts by the receipt's own (possibly repaired) key.
        await redis_coordinator.set_cached_receipt(request_key, resp)  # type: ignore[union-attr]
        await redis_coordinator.set_cached_receipt(  # type: ignore[union-attr]
            _receipt_cache_key(resp.idempotency_key), resp
        )

        return JSONResponse(content=json.loads(resp.model_dump_json()))
    except VerificationEvaluationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:
        # Any persistence/engine failure: 500, no cache population, no PASS returned.
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Verification failed to persist") from exc
    finally:
        # 12. Always release the Lua-guarded lock.
        await redis_coordinator.release_lock(request_key, worker_id)  # type: ignore[union-attr]


@app.get("/v1/receipts/{idempotency_key}")
async def get_receipt(idempotency_key: str) -> JSONResponse:
    _require_services()
    if not IDEMPOTENCY_KEY_RE.match(idempotency_key):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid idempotency_key format")

    cache_key = _receipt_cache_key(idempotency_key)
    stored = await redis_coordinator.get_cached_receipt(cache_key)  # type: ignore[union-attr]
    if stored is None:
        stored = await postgres_ledger.get_receipt(idempotency_key)  # type: ignore[union-attr]
        if stored is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Receipt not found")
        await redis_coordinator.set_cached_receipt(cache_key, stored)  # type: ignore[union-attr]
    return JSONResponse(content=json.loads(stored.model_dump_json()))


@app.post("/v1/policies/validate")
async def validate_policy(body: dict[str, Any]) -> JSONResponse:
    # Pure validation: no Redis/Postgres needed, so it stays usable when
    # the backing services are down.
    yaml_text = body.get("yaml_text")
    policy_raw = body.get("policy")

    if yaml_text is not None:
        import yaml

        try:
            raw = yaml.safe_load(yaml_text)
        except yaml.YAMLError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=f"Malformed YAML: {exc}") from exc
    elif policy_raw is not None:
        raw = policy_raw
    else:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Provide 'policy' JSON or 'yaml_text'")

    try:
        policy: VerificationPolicy = load_policy_from_dict(raw)
    except (PolicySyntaxError, PolicySecurityError) as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    return JSONResponse(content={"valid": True, "policy_hash": policy.policy_hash})


@app.get("/health")
async def health() -> JSONResponse:
    _require_services()
    redis_ok = False
    pg_ok = False
    try:
        await redis_coordinator.ping()  # type: ignore[union-attr]
        redis_ok = True
    except Exception:  # connectivity failure
        redis_ok = False
    try:
        await postgres_ledger.ping()  # type: ignore[union-attr]
        pg_ok = True
    except Exception:
        pg_ok = False

    if redis_ok and pg_ok:
        return JSONResponse(content={"status": "healthy"})
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"status": "degraded", "redis": redis_ok, "postgres": pg_ok},
    )
