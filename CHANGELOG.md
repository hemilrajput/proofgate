# Changelog

## [v0.1.0] — 2026-12-10

### Phase 0 — Foundation & Specs
- Repo scaffolding (`src/`, `tests/`, `docs/`, `config/`)
- `pyproject.toml` and baseline verification policy (`config/default_policies.yaml`)
- Full architecture, specification, ledger DDL, security, and benchmark docs

### Phase 1 — Pure Python Core Verification Engine
- Domain models (`models.py`, `errors.py`): Pydantic v2 `VerifyRequest`/`VerifyResponse`/`RuleViolation` and standardized errors
- Fact Graph builder (`graph/builder.py`): canonical JSON normalization, `Decimal` aggregation, entity indexing, `source_hash` (SHA-256)
- Safe AST evaluator (`verifier/ast_eval.py`): `ast.NodeVisitor` allowlist, zero `eval()`, depth/length limits, dunder blocking
- Policy loader + engine (`verifier/policy.py`, `verifier/engine.py`): `AST_EXPR`, `GROUNDING_REF`, `VARIANCE_CHECK` checks
- 25 deterministic unit/security tests

### Phase 2 — FastAPI Service, Redis Locks & PostgreSQL Ledger
- `ledger/redis_lock.py`: atomic `SET NX PX` mutex, Lua compare-and-delete release, JSON result cache
- `ledger/postgres.py`: parameterized `$n` SQL, transactional `audit_runs` + `claim_violations`, PII redaction
- `api/app.py`: FastAPI `POST /v1/verify`, `GET /v1/receipts/{key}`, `POST /v1/policies/validate`, `GET /health`; 2 MB payload cap, `policy_id` path-traversal guard, write-before-deliver, lock contention `409`
- `migrations/001_init_ledger.sql`: `audit_runs` + `claim_violations` DDL
- `docker-compose.yml` + `Dockerfile` + `.env.example`
- 19 offline unit tests (fakes, zero Redis/Postgres)

### Phase 3 — Markdown Extractor & Model-Agnostic Surgical Repair
- `extractor/markdown.py`: deterministic KV, table, citation, and percent extraction + line-span provenance
- `repair/provider.py`: `LLMProvider` Protocol + `OpenAICompatibleProvider`/`AnthropicProvider`/`GeminiProvider`/`FakeRepairProvider` (lazy imports)
- `repair/graph.py`: bounded `verify -> extract -> budget-guard -> patch -> re-verify` state machine, `FAIL_CLOSED` on exhausted attempts, token telemetry
- Markdown extraction wired into `VerifierEngine` (`format="markdown"`)

### Phase 4 — CLI, TypeScript SDK & Benchmarks
- `cli.py`: `proofgate verify`, `validate-policy`, `inspect-receipt` (exit 0 on PASS/REPAIRED, 2 on FAIL)
- `packages/ts-sdk/`: `@proofgate/sdk` typed client with `fetch`, `Retry-After` jitter, vitest-style tests
- `benchmarks/`: 120-case deterministic synthetic dataset (`seed=2026`), `run_eval.py`, `RESULTS.md` (100% recall, 0% FP, P95 1.177 ms)

### Phase 5 — CI/CD, Demo & Launch Polish
- `.github/workflows/ci.yml`: Python 3.11/3.12/3.13 matrix (ruff + pytest + benchmarks), TS SDK (Node 20/22), Docker integration (Postgres 16 + Redis 7)
- `examples/catch_and_heal_demo.py`: 10-second catch & heal demo (zero API keys)
- Multi-stage slim Python 3.12 production `Dockerfile`
- `CONTRIBUTING.md`, `CHANGELOG.md`
- `README.md` quickstarts + verified benchmark table
