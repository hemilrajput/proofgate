# Changelog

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
- **Audit trail (`ledger/postgres.py`, `migrations/001_init_ledger.sql`):** Parameterized `psycopg` queries, transactional `audit_runs` + `claim_violations`, Ed25519 signature persistence, and PII field redaction.
- **API service (`api/app.py`):** `POST /v1/verify`, `GET /v1/receipts/{key}`, `POST /v1/policies/validate`, `GET /health`, Ed25519 receipt signing (`crypto.py`), and `Content-Length` payload guards.

### CLI, TypeScript SDK & Synthetic Benchmarks
- **Terminal CLI (`cli.py`):** `proofgate verify`, `validate-policy`, `inspect-receipt`, `verify-receipt`, `explain`, and `list-packs`.
- **TypeScript SDK (`packages/ts-sdk/`):** `@proofgate/sdk` (`ProofGateClient`) v0.1.0 with `409 PG_LOCK_CONTENTION` backoff retries and full response types.
- **Benchmarks (`benchmarks/`):** 220-case deterministic synthetic dataset (`seed=2026`), `100.00%` scoped recall, `0.00%` false positives, `100.00%` determinism.
- **CI/CD & Packaging:** GitHub Actions (`.github/workflows/ci.yml`), `Dockerfile`, `docker-compose.yml`, and governance docs.
