# 04 — Build Roadmap & Execution Plan

This roadmap breaks ProofGate into 6 focused, verifiable phases from deterministic core verification through public launch.

---

## Roadmap Overview

```mermaid
flowchart LR
    P0["Phase 0: Foundation & Specs (Done)"] --> P1["Phase 1: Core Zero-LLM Engine (Done)"]
    P1 --> P2["Phase 2: FastAPI + Redis/PG Ledger (Done)"]
    P2 --> P3["Phase 3: Markdown Extractor & LangGraph Repair (Done)"]
    P3 --> P4["Phase 4: TypeScript SDK, CLI & Benchmarks (Done)"]
    P4 --> P5["Phase 5: CI/CD, Demo & Launch (Done)"]
```

---

## Phase 0 — Architecture & Specification *(Current — Completed)*

**Objective:** Lock system boundaries, security model, data schemas, and synthetic benchmarks before writing application code.

- [x] Directory structure (`src/`, `tests/`, `docs/`, `config/`)
- [x] `pyproject.toml` and baseline verification policy (`config/default_policies.yaml`)
- [x] Full architecture, specification, ledger DDL, security, and benchmark docs

---

## Phase 1 — Pure Python Core Verification Engine *(Completed)*

**Objective:** Build a zero-dependency-on-LLM verification kernel that works offline as an embedded Python library (`verify()`).

### Deliverables
- [x] **Domain Models (`src/proofgate/models.py` & `errors.py`):** Pydantic v2 schemas for `VerifyRequest`, `VerifyResponse`, `RuleViolation`, and standardized errors.
- [x] **Fact Graph Builder (`src/proofgate/graph/builder.py`):** Canonical JSON normalization, `Decimal` aggregation, entity indexing, and `source_hash` (SHA-256).
- [x] **Safe AST Evaluator (`src/proofgate/verifier/ast_eval.py`):** `ast.NodeVisitor` allowlist evaluator supporting arithmetic, comparisons, aggregates (`sum`, `abs`, `round`, `min`, `max`, `len`), zero `eval()`.
- [x] **Policy Loader & Engine (`src/proofgate/verifier/policy.py`, `engine.py`):** Loads YAML policies, compiles expressions at startup, runs `AST_EXPR` + `GROUNDING_REF` + `VARIANCE_CHECK`.
- [x] **Unit & Property Tests (`tests/unit/`):** 25 deterministic unit/security tests covering exact decimal math, tolerance edges, phantom ID detection, and AST injection rejection (`25 passed in 0.33s`).

### Definition of Done (Phase 1)
- [x] Running `pytest` executes all unit tests offline in `< 2 seconds` with 100% deterministic output.
- [x] Security tests verify `eval`/`__class__`/attribute-escape expressions raise `PolicySecurityError`.

---

## Phase 2 — FastAPI Service, Redis Atomic Locks & PostgreSQL Ledger *(Completed)*

> **Detailed Execution Playbook:** [docs/phases/PHASE_2_LEDGER_API.md](phases/PHASE_2_LEDGER_API.md)

**Objective:** Turn the pure library into a concurrency-safe microservice capable of serving Python, PHP/Laravel, or Node backends.

### Deliverables
1. [x] **PostgreSQL Ledger (`src/proofgate/ledger/postgres.py`):** Migration SQL + async repository writing `audit_runs`, `claim_violations`, and SHA-256 `proof_receipts`.
2. [x] **Redis Idempotency & Mutex (`src/proofgate/ledger/redis_lock.py`):** Atomic `SET NX PX` acquisition, Lua compare-and-delete release, and fast result caching.
3. [x] **FastAPI Gateway (`src/proofgate/api/app.py`):** `/v1/verify`, `/v1/receipts/{idempotency_key}`, `/v1/policies/validate`, and `/health`.
4. [x] **Docker Compose (`docker-compose.yml`):** One-command local Postgres 16 + Redis 7 + ProofGate API dev environment.
5. [x] **Concurrency Tests (`tests/integration/test_api_concurrency.py`):** Parallel async requests with identical `idempotency_key` prove exactly one execution and zero duplicate ledger rows.

### Definition of Done (Phase 2)
- [x] `POST /v1/verify` returns verified receipt in `< 35 ms` locally (cache miss) and `< 5 ms` (cache hit).
- [x] Concurrent duplicate requests are blocked cleanly via Redis mutex (`409` / cached replay).

---

## Phase 3 — Semi-Structured Markdown Extractor & LangGraph Surgical Repair *(Completed)*

> **Detailed Execution Playbook:** [docs/phases/PHASE_3_EXTRACTOR_REPAIR.md](phases/PHASE_3_EXTRACTOR_REPAIR.md)

**Objective:** Support real-world narrative Markdown reports (tables, bullet summaries, inline citations) and add targeted auto-healing.

### Deliverables
1. [x] **Markdown Claim Extractor (`src/proofgate/extractor/markdown.py`):** Extracts structured values from Markdown tables, currency figures, percentages, and `[ID:...]` entity tags.
2. [x] **Model-Agnostic LLM Providers (`src/proofgate/repair/provider.py`):** `LLMProvider` protocol with `OpenAICompatibleProvider` (GPT/Ollama/vLLM), `AnthropicProvider`, `GeminiProvider`, and `FakeRepairProvider`.
3. [x] **LangGraph Repair Workflow (`src/proofgate/repair/graph.py`):** Bounded state graph (`Verify -> IsolateFailedNodes -> SurgicalPatch -> ReVerify -> FailClosed`) with token-savings telemetry.
4. [x] **Mocked LLM Repair Tests:** `tests/unit/test_markdown_extractor.py` and `tests/unit/test_surgical_repair.py` verify `REPAIRED`, `FAIL_CLOSED`, and multi-provider adapters.

### Definition of Done (Phase 3)
- [x] Corrupted Markdown reports self-heal failed sections in `<= 2` attempts while leaving passing sections untouched.
- [x] Exhausted retries strictly return `FAIL_CLOSED` (never leaking unverified claims).

---

## Phase 4 — TypeScript SDK, CLI & Synthetic Benchmark Suite *(Completed)*

> **Detailed Execution Playbook:** [docs/phases/PHASE_4_SDK_CLI_BENCHMARKS.md](phases/PHASE_4_SDK_CLI_BENCHMARKS.md)

**Objective:** Make ProofGate immediately usable by JS/TS teams and prove accuracy with reproducible public benchmarks.

### Deliverables
1. [x] **CLI Tool (`src/proofgate/cli.py`):** `proofgate verify`, `validate-policy`, and `inspect-receipt` with CI exit codes (`0` pass, `2` fail).
2. [x] **TypeScript Client (`packages/ts-sdk/`):** Zero-dep `@proofgate/sdk` (`ProofGateClient`) with 409 lock-contention retry and Node test suite (`4 passed`).
3. [x] **Synthetic Benchmark Generator (`benchmarks/`):** 220 deterministic synthetic audit cases across 11 categories (`dataset_v1.jsonl`, `seed=2026`), `100.00%` recall, `0.00%` false positives, `100.00%` determinism (`RESULTS.md`).

### Definition of Done (Phase 4)
- [x] Benchmark report reproducible via `python benchmarks/run_eval.py --output benchmarks/RESULTS.md --verify-thresholds`.

---

## Phase 5 — Packaging, Documentation Polish & Public Launch *(Completed)*

> **Detailed Execution Playbook:** [docs/phases/PHASE_5_LAUNCH.md](phases/PHASE_5_LAUNCH.md)

**Objective:** Release ProofGate publicly with automated CI verification, runnable demos, and crisp contributor documentation.

### Deliverables
1. [x] **GitHub Actions CI (`.github/workflows/ci.yml`):** Automated `ruff` lint, `pytest` across Python `3.11`–`3.13`, benchmark threshold checks, TypeScript SDK (`Node 20`/`22`), and Docker Postgres 16 + Redis 7 integration tests (`6/6` passing).
2. [x] **10-Second Interactive Demo (`examples/catch_and_heal_demo.py`):** Offline runnable demo showing a deliberate LLM math lie + phantom SKU caught, diffed, and surgically repaired (`REPAIRED`).
3. [x] **Launch Documentation (`README.md`, `CONTRIBUTING.md`, `CHANGELOG.md`):** Verified benchmark table, multi-interface quickstarts, and clean contributor guide.
4. [x] **Repository Governance & Branch Protection:** `SECURITY.md`, `.github/CODEOWNERS`, PR/issue templates, Dependabot, and `main` protection rules requiring all 6 CI checks.

### Correctness hardening (validated post-launch)
- [x] Added `INV-006` / `INV-007` invariants (tax vs `subtotal * tax_rate`, discount vs source) so invented tax/discount values fail.
- [x] Added `INV-008` (`line_items_match_source`, `LINE_ITEM_MATCH` check type) so wrong per-line amounts in JSON/Markdown tables fail.
- [x] Added `INV-009` (`prose_amounts_match_grand_total`) so invented standalone currency amounts in Markdown prose (e.g. "we owe $9,999,999") fail.
- [x] Non-numeric claim amounts (`"$100"`, `NaN`) return `FAIL` instead of raising.
- [x] API `repair_provider` initialized (no more `503`); repair patch keys normalized; `repaired_output` added to `VerifyResponse`.
- [x] Ed25519 receipt signing wired into the API (`ed25519_signature`), covered by a test that runs the real `lifespan`.
- [x] `Dockerfile` installs `proofgate` on the runtime Python path; `httpx` imported lazily in the CLI.
- [x] Benchmark re-verified: 100% recall, 0% false positives, 100% determinism.

---

## Next — Hardening Backlog *(P0 done; P1–P3 open)*

A two-pass review on 2026-12-14 (v0.3.0) found 45 issues (9 P0, 17 P1, 5 P2, 14 P3). The details, reproduction scripts, and a 6-sprint plan are in **[IMPROVEMENT_REPORT.md](IMPROVEMENT_REPORT.md)**. P0 items:

- [x] **P0-1** Conflicting duplicate Markdown labels (two different `Grand total` lines) pass verification (false negative).
- [x] **P0-2** Quadratic key/value regex plus synchronous `verify()` on the event loop: one long line stalls the whole API.
- [x] **P0-3** Exponent-notation Markdown values raise an uncaught `decimal.Overflow` (crash / 500).
- [x] **P0-4** Fail-open policy semantics: `SCHEMA_INVARIANT` silently ignored; `when_present` hides invalid values.
- [x] **P0-5** Ed25519 signing is never applied in the API.
- [x] **P0-6** The Docker image and non-editable installs can't find `migrations/`, so API startup fails.
- [x] **P0-7** Correct Markdown line-item tables (`$` cells, `Unit Price`/`Line Total` headers) fail INV-008.
- [x] **P0-8** Repair merge accepts changes outside failing fields; Markdown repair replaces the whole document.
- [x] **P0-9** The Markdown repair prompt asks real LLMs for JSON but treats the reply as Markdown.

Also closed: P1-5, P1-6, P1-12 (ledger redaction only), P3-1, P3-10. P1-1 (connection pool that recovers after a PostgreSQL restart) and P1-2 (repair settings are part of the request key) are closed too. Partly closed: P1-4 (re-check after lock and insert race; lock renewal remains). P1-3 stays open: the ledger does not store `repaired_output`, so an uncached repeat of a repaired request runs repair again.
