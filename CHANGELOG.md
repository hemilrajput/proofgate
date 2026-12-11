# Changelog

## [v0.3.0] — 2026-12-11

Stability release: every change below is a measured correctness or robustness
fix, each covered by a regression test. 107 unit tests, 220-case benchmark at
100.00% recall / 0.00% false positives / 100.00% determinism, 6/6 CI jobs green.

### Correctness
- **Policy packs:** `numeric_tolerances` used wrong field names (`currency_abs`/`pct_abs`) and were silently ignored — every pack ran with defaults (clinical dosage declared `0.001`, actually used `0.01`). Fixed in all 5 packs; regression test asserts declared tolerances reach the loaded policy.
- **Policy packs:** `inventory_reconciliation` GROUNDING_REF used nonexistent `claim_path`/`source_path` fields; replaced with `target_fields`.
- **Evaluator:** `within()` / `all_within()` return `False` for `None`/non-numeric values instead of raising `InvalidOperation`.
- **Fact graph:** `to_decimal()` normalizes comma-grouped thousands (`"1,234.56"` → `Decimal("1234.56")`).
- **Extractor:** backticked field names (`` `grand_total` ``) are no longer treated as entity citations, while `` `SKU-205` `` still is; underscored KV labels (`` `tax_amount` ``) map to their claim key.
- **Extractor:** multiple Markdown tables merge into `claims.items` instead of the last table overwriting the line-items table.
- **Extractor:** unrecognized KV labels (`Total: $420.50`) still contribute currency amounts to `prose_amounts` for INV-009.

### Concurrency & Ledger
- Repair requests acquire the Redis mutex with a `120 s` TTL (default `15 s` is shorter than a slow LLM round-trip, which could admit a duplicate worker mid-repair).
- REPAIRED receipts are cached under both the receipt key and the original request key (Postgres stores under the repaired key).
- `save_receipt()` skips idempotent replays: `ON CONFLICT DO NOTHING` previously still inserted violation rows against a fresh `run_id`, aborting the transaction on the foreign key.
- `audit_runs` gains an `ed25519_signature` column (additive `ALTER` for existing ledgers); signed receipts survive ledger replay.
- Corrupted Redis cache entries are treated as cache misses instead of failing the request.

### API & CLI
- `/v1/verify` rejects oversized payloads on the declared `Content-Length` before buffering the body; invalid headers return `400`.
- `/v1/policies/validate` no longer requires Redis/Postgres (pure validation).
- Ed25519 signing key is validated at startup (fail fast on malformed PEM; a configured-but-unreadable key file is a hard error).
- CLI: `verify-receipt`, `explain`, and `list-packs` report missing/malformed files, invalid packs, and bad public keys as clean exit-code-1 errors instead of tracebacks.

### Repair
- The LLM prompt now includes `claim_path`, claimed value, expected value, and message per failing node (previously only the invariant ID); AI-controlled values are truncated to bound prompt size and injection surface. Re-verification remains the sole authority.

### TypeScript SDK
- `VerifyResponse` types synced with the Python contract (`ed25519_signature`, `coverage`, `repair_lineage`, `repaired_output`); `RepairConfig` gains `max_tokens` and `failure_mode`; new `ExtractionCoverage`, `RepairAttemptRecord`, `RepairLineage` exports.

### Benchmarks & Docs
- Dataset expanded to 220 cases across 11 categories (adds `tax_rate_error`, `discount_error`, `line_item_error`, `prose_amount_error`, `clean_markdown`).
- `run_eval.py` renders the dataset size dynamically; case counts and category lists synced across README, roadmap, and benchmark docs.

## [v0.2.0] — 2026-12-11

### Verification policy (`config/default_policies.yaml`)
- Added `INV-008` (`line_items_match_source`, `LINE_ITEM_MATCH`): bidirectional line-item matching — claimed items verified against source, and source items missing from claim are flagged.
- Added `INV-009` (`prose_amounts_match_grand_total`): standalone currency amounts in Markdown prose must match grand total within tolerance.

### Engine (`verifier/engine.py`)
- `LINE_ITEM_MATCH` is now bidirectional: source line items missing from claim output fail with `MISSING_CLAIM_FIELD`.

### Markdown extractor (`extractor/markdown.py`)
- Fixed `_ENTITY_ID` regex to match multi-segment IDs like `INV-2026-1001` and `SKU-ABC-123` (previously stopped at first `-`).
- Standalone currency amounts in prose are now extracted into `claims.prose_amounts` for INV-009 verification.

### Benchmarks (`benchmarks/`)
- Dataset expanded from 200 to 220 cases (11 categories × 20).
- New `clean_markdown` category tests for false positives on clean Markdown output.
- All 220 cases: 100.00% recall, 0.00% false positives, 100.00% determinism.

## [v0.1.0] — 2026-12-11

### Verification policy (`config/default_policies.yaml`)
- Added `INV-006` (`tax_matches_source_rate`): reported tax must equal `subtotal * tax_rate`.
- Added `INV-007` (`discount_matches_source`): reported discount must equal `source.discount_amount`.
- Added `INV-008` (`line_items_match_source`): every claimed line item (by SKU) must match its source amount within tolerance. Catches wrong per-line amounts in JSON and Markdown table outputs.
- Added `INV-009` (`prose_amounts_match_grand_total`): every standalone currency amount in Markdown prose must match grand total within tolerance. Catches invented figures like "we owe $9,999,999".
- Fake tax/discount values that were previously self-consistent now correctly fail.

### Engine (`verifier/ast_eval.py`)
- Non-numeric claim values (e.g. `"$100"`, `NaN`) no longer raise an unhandled
  `TypeError`; they now surface as `FAIL` instead of crashing.
- Added `all_within()` helper for list-wise tolerance checks.

### Repair (`api/app.py`, `repair/graph.py`, `models.py`)
- `repair_provider` is initialized in the API lifespan (env-driven, defaults to
  `FakeRepairProvider` so repair works without API keys; no more `503`).
- `_merge_patch` now accepts claim_path keys (`$.grand_total`) as well as plain
  field names (`grand_total`).
- `VerifyResponse` gains a `repaired_output` field carrying the final repaired payload.
- Ed25519 receipt signing is wired into the API (`PG_SIGNING_PRIVATE_KEY_PEM` /
  `PG_SIGNING_PRIVATE_KEY_PATH`), populating `ed25519_signature`.

### Packaging (`Dockerfile`, `cli.py`)
- `Dockerfile` now installs the `proofgate` package into the runtime `/install`
  prefix (fixes `ModuleNotFoundError`).
- `httpx` is imported lazily in `cli.py` so plain `pip install .` (no extras)
  no longer breaks the CLI.

### Benchmarks (`benchmarks/`)
- Dataset expanded from 120 to 200 cases (10 categories × 20).
- New `tax_rate_error` category tests INV-006 (wrong tax, consistent total).
- New `discount_error` category tests INV-007 (wrong discount, consistent total).
- New `line_item_error` category tests INV-008 (wrong line item amount).
- New `prose_amount_error` category tests INV-009 (wrong prose amount in Markdown).
- All 200 cases: 100.00% recall, 0.00% false positives, 100.00% determinism.

## [v0.0.1] — 2026-12-10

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
