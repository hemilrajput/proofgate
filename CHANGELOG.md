# Changelog

## [v0.1.0] — 2026-12-10

### Core Verification Engine
- Domain contracts (`models.py`, `errors.py`): Pydantic v2 `VerifyRequest`, `VerifyResponse`, `RuleViolation`, and standardized error codes.
- Ground-Truth Fact Graph (`graph/builder.py`): canonical JSON SHA-256 hashing, `Decimal` normalization, and recursive entity ID indexing.
- Safe AST evaluator (`verifier/ast_eval.py`): `ast.NodeVisitor` allowlist, zero `eval()`/`exec()`, AST depth/length caps, and dunder blocking.
- Policy loader & verifier (`verifier/policy.py`, `verifier/engine.py`): `AST_EXPR`, `GROUNDING_REF`, and `VARIANCE_CHECK` evaluation.

### FastAPI Service, Redis Locks & PostgreSQL Audit Ledger
- Distributed coordination (`ledger/redis_lock.py`): atomic `SET NX PX` mutex, Lua compare-and-delete release, and JSON receipt caching.
- Audit trail (`ledger/postgres.py`, `migrations/001_init_ledger.sql`): parameterized `psycopg` queries, transactional `audit_runs` + `claim_violations`, and PII field redaction.
- API service (`api/app.py`): `POST /v1/verify`, `GET /v1/receipts/{key}`, `POST /v1/policies/validate`, `GET /health` with 2 MB payload limits and `policy_id` path-traversal protection.
- Containerized dev stack (`Dockerfile`, `docker-compose.yml`, `.env.example`) and integration concurrency tests.

### Markdown Claim Extraction & Model-Agnostic Surgical Repair
- Markdown extractor (`extractor/markdown.py`): deterministic key-value, pipe table, variance percentage, and `[ID:...]` citation parsing with line-span provenance.
- Provider-agnostic repair adapters (`repair/provider.py`): `LLMProvider` protocol with `OpenAICompatibleProvider` (OpenAI/Ollama/vLLM), `AnthropicProvider`, `GeminiProvider`, and `FakeRepairProvider`.
- Bounded repair loop (`repair/graph.py`): `verify -> extract_failed -> budget_guard -> surgical_patch -> re-verify`, `FAIL_CLOSED` on exhausted retries, and token-savings telemetry.

### CLI, TypeScript SDK & Synthetic Benchmarks
- Terminal CLI (`cli.py`): `proofgate verify`, `validate-policy`, and `inspect-receipt` with CI-friendly exit codes (`0` pass/repaired, `2` fail).
- TypeScript SDK (`packages/ts-sdk/`): `@proofgate/sdk` (`ProofGateClient`) with `409 PG_LOCK_CONTENTION` backoff retries and zero runtime dependencies.
- Synthetic evaluation suite (`benchmarks/`): 120-case deterministic dataset (`seed=2026`), `100.00%` scoped recall, `0.00%` clean baseline false positives, `P95 = 1.177 ms`.

### CI/CD & Launch Tooling
- GitHub Actions workflow (`.github/workflows/ci.yml`) covering Python `3.11`–`3.13`, Node `20`/`22` TS SDK, and Postgres/Redis integration tests.
- Governance & security tooling (`SECURITY.md`, `.github/CODEOWNERS`, `.github/PULL_REQUEST_TEMPLATE.md`, issue templates, and Dependabot).
- Runnable 10-second offline demo (`examples/catch_and_heal_demo.py`).
