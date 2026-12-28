# Phase 2 Playbook — FastAPI Service, Redis Atomic Locks & PostgreSQL Ledger

**Goal:** Expose ProofGate's pure Phase 1 engine as a concurrency-safe HTTP verification microservice backed by Redis distributed locks/caching and an immutable PostgreSQL audit trail.

**Prerequisites:** Phase 1 complete (`python -m pytest -v` passing 25 tests). Reference [03_SPECIFICATION.md](../03_SPECIFICATION.md) and [05_DATA_MODEL_AND_LEDGER.md](../05_DATA_MODEL_AND_LEDGER.md).

---

## 1. Exact Target Files to Create / Update

```text
proofgate/
├── .env.example                            # Sample DATABASE_URL, REDIS_URL, LOG_LEVEL, POLICY_DIR
├── docker-compose.yml                      # Local Postgres 16 + Redis 7 + ProofGate API dev stack
├── src/proofgate/
│   ├── models.py                           # Add IN_PROGRESS_LOCKED status + PG_LOCK_CONTENTION code
│   ├── ledger/
│   │   ├── __init__.py
│   │   ├── migrations/001_init_ledger.sql  # DDL from docs/05_DATA_MODEL_AND_LEDGER.md
│   │   ├── redis_lock.py                   # Distributed NX PX lock + Lua release + JSON cache
│   │   └── postgres.py                     # Async/parameterized audit_runs + claim_violations repo
│   └── api/
│       ├── __init__.py
│       ├── settings.py                     # Env config (Pydantic BaseSettings or dataclass)
│       └── app.py                          # FastAPI routes + dependency injection + payload size limit
└── tests/
    ├── unit/
    │   └── test_redis_lock_and_ledger.py   # FakeRedis & FakePostgres unit tests (100% offline)
    └── integration/
        └── test_api_concurrency.py         # Marked @pytest.mark.integration for Docker test
```

---

## 2. Detailed Component Contracts

### 2.1 Model Extensions (`src/proofgate/models.py`)
Add to existing enums without breaking Phase 1 tests:
- `VerificationStatus.IN_PROGRESS_LOCKED = "IN_PROGRESS_LOCKED"`
- `ErrorCode.LOCK_CONTENTION = "PG_LOCK_CONTENTION"`
- `ErrorCode.REPAIR_EXHAUSTED = "PG_REPAIR_EXHAUSTED"` (prep for Phase 3)

### 2.2 Redis Atomic Mutex & Result Cache (`src/proofgate/ledger/redis_lock.py`)
Define `RedisCoordinator` accepting an async Redis client protocol (so unit tests can inject an in-memory fake):
- **Lock Key:** `f"pg:lock:{idempotency_key}"`
- **Cache Key:** `f"pg:result:{idempotency_key}"`
- **Acquire:** `SET key worker_id NX PX 15000` -> returns `bool`.
- **Release (Mandatory Lua Compare-and-Delete):**
  ```lua
  if redis.call("get", KEYS[1]) == ARGV[1] then
      return redis.call("del", KEYS[1])
  else
      return 0
  end
  ```
- **Cache Read/Write:** `get_cached_receipt(key) -> VerifyResponse | None` and `set_cached_receipt(key, resp, ttl_seconds=3600)`.

### 2.3 PostgreSQL Audit Repository (`src/proofgate/ledger/postgres.py`)
Define `PostgresLedger`:
- **`ensure_schema()` / migration SQL (`src/proofgate/ledger/migrations/001_init_ledger.sql`):** Exact `audit_runs` and `claim_violations` tables from `docs/05_DATA_MODEL_AND_LEDGER.md`.
- **`get_receipt(idempotency_key: str) -> VerifyResponse | None`:** Parameterized `SELECT` joining `audit_runs` and `claim_violations`.
- **`save_receipt(req: VerifyRequest, resp: VerifyResponse, *, repair_attempts: int = 0) -> None`:**
  - Single transaction (`INSERT INTO audit_runs ... ON CONFLICT (idempotency_key) DO NOTHING`) + batch insert into `claim_violations`.
  - **Strict rule:** All queries parameterized (`$1` / `%s`). Never log raw `source_data` or sensitive fields.

### 2.4 FastAPI Service (`src/proofgate/api/app.py`)
Endpoints required by `docs/03_SPECIFICATION.md`:
1. `POST /v1/verify`:
   - Enforce max payload size (`2 MB` -> HTTP `413`).
   - Resolve `policy_id` safely from `POLICY_DIR` (prevent path traversal: allow alphanumeric/underscore/hyphen IDs only!).
   - Compute `idempotency_key` (`FactGraphBuilder` + `output_hash` + `policy_hash`).
   - Check Redis cache -> if hit, return immediately.
   - Check Postgres ledger -> if hit, warm Redis cache and return.
   - Acquire Redis lock -> if contention (`False`), return HTTP `409` with `status: IN_PROGRESS_LOCKED`, `error_code: PG_LOCK_CONTENTION`, and `Retry-After: 1` header.
   - Inside `try ... finally`: run `VerifierEngine.verify(...)`, persist to Postgres (`Write-Before-Deliver`!), cache in Redis, release Redis lock via Lua.
2. `GET /v1/receipts/{idempotency_key}`: Validate 64-char hex format -> return stored receipt or `404`.
3. `POST /v1/policies/validate`: Accept YAML text or policy JSON -> validate via `load_policy_from_dict` -> return `{valid: true, policy_hash}` or `422` with `PG_POLICY_SYNTAX_ERROR` / `PG_POLICY_SECURITY_ERROR`.
4. `GET /health`: Check Redis `PING` + Postgres `SELECT 1` -> `200` if healthy, `503` if degraded.

---

## 3. Security & Error Requirements

- **Path Traversal Guard:** Reject `policy_id` containing `/`, `\`, or `..` when loading YAML files from `POLICY_DIR`.
- **PII Redaction Hook:** Before writing `claim_violations.claimed_value`, mask keys matching configured sensitive patterns (`email`, `ssn`, `phone`, `token`, `password`).
- **No Unhandled Exceptions:** Map `PolicySyntaxError` / `PolicySecurityError` to clean JSON error responses (`422`), never stack traces.

---

## 4. Required Tests & Acceptance Criteria

1. **Unit Tests (Must run 100% offline with fakes/mocks):**
   - Lua lock release rejects deletion when `worker_id` does not match (simulates expired lock).
   - Concurrent coroutine storm on same `idempotency_key` triggers `VerifierEngine.verify` **exactly once**; competing calls see cache hit or `409 PG_LOCK_CONTENTION`.
   - `Write-Before-Deliver`: If Postgres write raises an error, `/v1/verify` returns `500` and does **not** populate Redis cache or return `PASS`.
   - `policy_id` path traversal (`../../etc/passwd`) is blocked with `400/422`.
   - Payload > 2 MB returns `413`.
2. **Integration Tests (Docker Compose):**
   - Real Postgres 16 + Redis 7 verification flow + duplicate concurrent `asyncio.gather` HTTP calls produce 1 row in `audit_runs`.

### Verification Commands
```bash
# Offline unit suite (must stay < 2s)
python -m pytest tests/unit -v

# Optional full integration with Docker
docker compose up -d
python -m pytest -m integration -v
```
