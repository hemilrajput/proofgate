# 05 — Data Model, Redis Locks & Proof Ledger

## 1. Idempotency & Cryptographic Receipt Hashing

Every verification call computes three canonical SHA-256 hashes (sorted keys, UTF-8, compact separators `(",", ":")` so formatting differences never alter hashes):

1. `source_hash = sha256(canonical_json(source_data))`
2. `output_hash = sha256(canonical_json(ai_output))`
3. `policy_hash = sha256(canonical_json(compiled_policy))`

From these, ProofGate derives the deterministic key and final receipt signature:

```text
idempotency_key = sha256(f"{source_hash}:{output_hash}:{policy_hash}")
receipt_signature = sha256(
    f"{idempotency_key}:{status}:{canonical_json(violations)}:{verified_at_iso}"
)
```

Repair settings change the outcome without changing the payload, so replay and locking use a separate `request_key`:

```text
request_key = idempotency_key                                            # repair disabled
request_key = sha256(f"{idempotency_key}:{canonical_json(repair)}")      # repair enabled
```

One `idempotency_key` can therefore have several runs; `GET /v1/receipts/{idempotency_key}` returns the most recent.

`receipt_signature` is an unkeyed digest (anyone can recompute it), so it proves integrity, not authenticity. When an Ed25519 signing key is configured (`PG_SIGNING_PRIVATE_KEY_PEM` or `PG_SIGNING_PRIVATE_KEY_PATH`), the API additionally populates `ed25519_signature` over the canonical receipt payload, which can be verified offline with the public key (`proofgate verify-receipt`).

---

## 2. Redis Atomic Concurrency & Cache Design

To prevent race conditions when webhooks, job queues, or multi-tab requests trigger duplicate verifications or duplicate surgical repair LLM calls:

### Key Schema

| Key Pattern | Type | TTL | Purpose |
|---|---|---|---|
| `pg:lock:{request_key}` | String (`worker_uuid`) | `15000 ms` (`120000 ms` when repair is enabled, since LLM round-trips can outlive the default) | Distributed mutex ensuring only one worker runs verification/repair per unique payload |
| `pg:result:{request_key}` | JSON String | `3600 s` | Replay cache for already-verified identical requests |
| `pg:result:receipt:{idempotency_key}` | JSON String | `3600 s` | Latest receipt, for `GET /v1/receipts` |

### Atomic Acquisition & Safe Release

**Acquire:**
```text
SET pg:lock:{request_key} {worker_uuid} NX PX 15000
```

**Release (Lua compare-and-delete so an expired lock never deletes another worker's lock):**
```lua
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
```

---

## 3. PostgreSQL Audit Trail Schema

Every production verification run writes an immutable audit log inside a single database transaction.

```sql
CREATE TABLE IF NOT EXISTS audit_runs (
    id                 UUID PRIMARY KEY,
    idempotency_key    CHAR(64) NOT NULL,
    request_id         VARCHAR(64) NOT NULL,
    policy_id          VARCHAR(128) NOT NULL,
    policy_version     VARCHAR(32) NOT NULL,
    source_hash        CHAR(64) NOT NULL,
    output_hash        CHAR(64) NOT NULL,
    policy_hash        CHAR(64) NOT NULL,
    status             VARCHAR(24) NOT NULL CHECK (
                           status IN ('PASS', 'FAIL', 'REPAIRED', 'FAIL_CLOSED')
                       ),
    rules_checked      INTEGER NOT NULL,
    blocking_failures  INTEGER NOT NULL,
    warning_count      INTEGER NOT NULL,
    repair_attempts    INTEGER NOT NULL DEFAULT 0,
    latency_ms         NUMERIC(10, 3) NOT NULL,
    receipt_signature  CHAR(64) NOT NULL,
    ed25519_signature  TEXT,
    verified_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    request_key        CHAR(64) NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_audit_runs_request_key
    ON audit_runs (request_key);

CREATE INDEX IF NOT EXISTS idx_audit_runs_idempotency_time
    ON audit_runs (idempotency_key, verified_at DESC);

CREATE INDEX IF NOT EXISTS idx_audit_runs_status_time
    ON audit_runs (status, verified_at DESC);


CREATE TABLE IF NOT EXISTS claim_violations (
    id                 UUID PRIMARY KEY,
    audit_run_id       UUID NOT NULL REFERENCES audit_runs(id) ON DELETE CASCADE,
    invariant_id       VARCHAR(64) NOT NULL,
    severity           VARCHAR(16) NOT NULL CHECK (severity IN ('BLOCKING', 'WARNING')),
    error_code         VARCHAR(64) NOT NULL,
    claim_path         TEXT NOT NULL,
    claimed_value      TEXT,
    expected_value     TEXT,
    delta              TEXT,
    message            TEXT NOT NULL,
    repaired           BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_claim_violations_run_id
    ON claim_violations (audit_run_id);
```

---

## 4. Consistency Rules

1. **Write-Before-Deliver:** An API response returning `PASS` or `REPAIRED` must only be emitted *after* the PostgreSQL commit succeeds (when ledger mode is enabled).
2. **Idempotent Replay:** If `audit_runs` already contains the `request_key`, ProofGate returns the persisted receipt without re-invoking any repair LLM. Exception: a `REPAIRED` run is stored under its repaired payload, because the ledger does not hold `repaired_output`; once the cache expires, repeating the original request repairs again.
3. **Full Lineage on Repair:** When status transitions `FAIL -> REPAIRED`, `claim_violations` preserves the initial caught errors with `repaired = TRUE` so auditors can see *what* the AI originally got wrong and how ProofGate corrected it.
