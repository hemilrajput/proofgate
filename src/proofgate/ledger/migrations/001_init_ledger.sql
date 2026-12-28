-- Phase 2: ProofGate immutable audit ledger schema.
-- Immutable audit trail with audit_runs and claim_violations tables.
-- All identifiers are synthetic/generic; no proprietary employer schema.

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
                           status IN ('PASS', 'FAIL', 'REPAIRED', 'FAIL_CLOSED', 'IN_PROGRESS_LOCKED')
                      ),
    rules_checked      INTEGER NOT NULL,
    blocking_failures  INTEGER NOT NULL,
    warning_count      INTEGER NOT NULL,
    repair_attempts    INTEGER NOT NULL DEFAULT 0,
    latency_ms         NUMERIC(10, 3) NOT NULL,
    receipt_signature  CHAR(64) NOT NULL,
    ed25519_signature  TEXT,
    prev_receipt_hash  CHAR(64),
    verified_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Additive migration for ledgers created before Ed25519 receipt signing.
ALTER TABLE audit_runs ADD COLUMN IF NOT EXISTS ed25519_signature TEXT;

-- request_key = idempotency_key plus the repair settings. Uniqueness lives here
-- so a verify-only FAIL and a later repair run of the same payload both persist.
ALTER TABLE audit_runs ADD COLUMN IF NOT EXISTS request_key CHAR(64);
CREATE UNIQUE INDEX IF NOT EXISTS uq_audit_runs_request_key
    ON audit_runs (request_key);
UPDATE audit_runs SET request_key = idempotency_key WHERE request_key IS NULL;
ALTER TABLE audit_runs ALTER COLUMN request_key SET NOT NULL;

DROP INDEX IF EXISTS uq_audit_runs_idempotency;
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
