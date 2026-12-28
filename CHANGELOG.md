# Changelog

## [Unreleased]

### Fixed
- **Verification:** line-item amounts are matched by column meaning, not column order; unparseable amounts are reported on their own row; exponent, `NaN`, and `Infinity` values in Markdown are no longer accepted as numbers; badly typed or `NaN` claims fail the rule instead of raising; a JSON field ending in `_conflict` no longer triggers a false `PG_CONFLICTING_CLAIM`.
- **Performance:** Markdown scanning is linear on adversarial lines, and verification runs off the API event loop.
- **Repair:** patches may only touch claims covered by a failing rule. Markdown repair uses line-level patches, so passing lines stay unchanged. Malformed LLM replies count as rejected attempts.
- **API:** Ed25519 signing key is now applied; missing policies return `404`; undecodable bodies return `422`; stored receipts are re-checked after the lock is acquired.
- **Ledger:** concurrent requests no longer interleave on the shared connection; losing an insert race no longer breaks the foreign key; PII quoted in violation messages is redacted.
- **Idempotency:** enabling repair (or changing its settings) after a stored `FAIL` now runs the repair instead of replaying the old failure, and both outcomes are recorded.
- **Ledger connections:** the API uses a connection pool (`PG_POOL_MAX_SIZE`, default 10) that recovers after a PostgreSQL restart.
- **Packaging:** migrations ship inside the package, and the Docker build includes the metadata files it needs.

### Changed
- **Upgrade note:** startup adds `audit_runs.request_key` and moves the unique constraint onto it. Stop older API versions first; they cannot write to the upgraded table.
- `GET /v1/receipts/{idempotency_key}` returns the most recent run for that key.
- The `ledger` extra now installs `psycopg-pool`.
- An unknown `REPAIR_PROVIDER` now stops startup instead of silently using the fake provider.
- A full-document Markdown patch that adds, removes, or edits passing lines is now rejected.

## [v0.1.0] — 2026-12-15

Initial stable release of ProofGate.

### Core Verification Engine
- **Domain contracts (`models.py`, `errors.py`):** Pydantic v2 `VerifyRequest`, `VerifyResponse`, `RuleViolation`, `MissingFieldError`, and standardized error codes (including `PG_CONFLICTING_CLAIM`).
- **Ground-Truth Fact Graph (`graph/builder.py`):** Canonical JSON SHA-256 hashing, `Decimal` normalization (with comma-grouped thousands and magnitude/exponent bounds), and recursive entity ID indexing.
- **Safe AST evaluator (`verifier/ast_eval.py`):** `ast.NodeVisitor` allowlist, zero `eval()`/`exec()`, AST depth/length caps, dunder blocking, `within()` / `all_within()` helpers, and bounded `Decimal` arithmetic (`Overflow`/`DecimalException` handled safely).
- **Policy loader & verifier (`verifier/policy.py`, `verifier/engine.py`):** `AST_EXPR`, `GROUNDING_REF`, `VARIANCE_CHECK`, and bidirectional `LINE_ITEM_MATCH` evaluation; strict fail-closed handling (unimplemented `SCHEMA_INVARIANT` rejected at load time; `when_present` skips only on `MissingFieldError`).
- **Default policy & domain packs (`config/`):** `INV-001`–`INV-009` baseline policy plus 5 domain packs (`clinical_dosage`, `financial_variance`, `inventory_reconciliation`, `rag_citations`, `sql_analytics`).

### Markdown Claim Extraction & Surgical Repair
- **Markdown extractor (`extractor/markdown.py`):** Linear non-backtracking key-value parser, parsed numeric table cells, multi-table merging, multi-segment entity ID extraction, prose currency extraction, and conflicting duplicate claim detection.
- **Provider-agnostic repair adapters (`repair/provider.py`):** `LLMProvider` protocol with `OpenAICompatibleProvider`, `AnthropicProvider`, `GeminiProvider`, and `FakeRepairProvider`.
- **Bounded repair loop (`repair/graph.py`):** Monotonicity guardrails, token/attempt budgets, `FAIL_CLOSED` / `FAIL_OPEN` modes, and full `repair_lineage`.

### FastAPI Service, Redis Locks & PostgreSQL Audit Ledger
- **Distributed coordination (`ledger/redis_lock.py`):** Atomic `SET NX PX` mutex (120 s TTL for repair), Lua compare-and-delete release, and JSON receipt caching.
- **Audit trail (`ledger/postgres.py`, `ledger/migrations/001_init_ledger.sql`):** Parameterized `psycopg` queries, transactional `audit_runs` + `claim_violations`, Ed25519 signature persistence, and PII field redaction.
- **API service (`api/app.py`):** `POST /v1/verify`, `GET /v1/receipts/{key}`, `POST /v1/policies/validate`, `GET /health`, Ed25519 receipt signing (`crypto.py`), and `Content-Length` payload guards.

### CLI, TypeScript SDK & Synthetic Benchmarks
- **Terminal CLI (`cli.py`):** `proofgate verify`, `validate-policy`, `inspect-receipt`, `verify-receipt`, `explain`, and `list-packs`.
- **TypeScript SDK (`packages/ts-sdk/`):** `@proofgate/sdk` (`ProofGateClient`) v0.1.0 with `409 PG_LOCK_CONTENTION` backoff retries and full response types.
- **Benchmarks (`benchmarks/`):** 220-case deterministic synthetic dataset (`seed=2026`), `100.00%` scoped recall, `0.00%` false positives, `100.00%` determinism.
- **CI/CD & Packaging:** GitHub Actions (`.github/workflows/ci.yml`), `Dockerfile`, `docker-compose.yml`, and governance docs.
