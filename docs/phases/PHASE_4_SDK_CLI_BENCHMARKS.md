# Phase 4 Playbook — TypeScript SDK, CLI & Synthetic Benchmarks

**Goal:** Deliver a terminal CLI for Python/CI workflows, an official typed TypeScript client (`@proofgate/sdk`) for Node/Next.js/Laravel-TS stacks, and a reproducible 120-case synthetic benchmark proving ProofGate's accuracy, latency, and token savings.

**Prerequisites:** Phase 3 complete. Reference [07_BENCHMARKS_AND_DEMO.md](../07_BENCHMARKS_AND_DEMO.md).

---

## 1. Exact Target Files to Create

```text
proofgate/
├── pyproject.toml                       # Add [project.scripts] proofgate = "proofgate.cli:main"
├── src/proofgate/cli.py                 # CLI commands: verify, validate-policy, inspect-receipt
├── packages/
│   └── ts-sdk/
│       ├── package.json                 # @proofgate/sdk (ESM + CJS, zero heavy runtime deps)
│       ├── tsconfig.json                # Strict TypeScript config
│       ├── src/
│       │   ├── index.ts                 # Public exports
│       │   ├── client.ts                # ProofGateClient (verify, getReceipt, validatePolicy)
│       │   └── types.ts                 # Mirror VerifyRequest, VerifyResponse, RuleViolation, ErrorCode
│       └── tests/
│           └── client.test.ts           # Vitest / Node native test runner with mocked fetch
└── benchmarks/
    ├── generate_dataset.py              # Deterministic seeded generator -> dataset_v1.jsonl (120 cases)
    ├── dataset_v1.jsonl                 # Committed synthetic eval dataset (20 cases x 6 categories)
    ├── run_eval.py                      # Evaluates ProofGate + optional LLM-as-a-Judge baseline
    └── RESULTS.md                       # Reproducible output table (Catch Rate, FP%, P95 ms, Token Savings)
```

---

## 2. Detailed Deliverables

### 2.1 CLI Tool (`src/proofgate/cli.py`)
Use Python stdlib `argparse` (or `typer` only if justified) so the core CLI works with minimal dependencies:
- `proofgate verify --source invoice.json --output ai_report.json --policy config/default_policies.yaml --json`
  - Exit code `0` on `PASS` / `REPAIRED`, non-zero (`2`) on `FAIL` / `FAIL_CLOSED` (CI-gate friendly!).
- `proofgate validate-policy config/default_policies.yaml`
  - Compiles all invariants via `load_policy`, prints `policy_hash` or exact security/syntax violation.

### 2.2 TypeScript Client SDK (`packages/ts-sdk/`)
Designed for Node.js, Next.js, and TypeScript backends calling the Phase 2 ProofGate HTTP API:
- Zero runtime dependencies (uses standard `fetch` + strict TS interfaces).
- Typed `ProofGateError` surfacing `errorCode`, `httpStatus`, and `violations`.
- Automatic `Retry-After` jittered retry helper when receiving `409 PG_LOCK_CONTENTION`.

### 2.3 Synthetic Benchmark Suite (`benchmarks/`)
Per [07_BENCHMARKS_AND_DEMO.md](../07_BENCHMARKS_AND_DEMO.md), generate `120` deterministic synthetic audit cases (`seed=2026`):
1. `20` Clean Baseline (`PASS` expected)
2. `20` Subtotal / Sum Drift (`FAIL INV-001`)
3. `20` Tax / Discount Equation Error (`FAIL INV-002`)
4. `20` Phantom Entity Citation (`FAIL INV-004 / PG_PHANTOM_CITATION`)
5. `20` Percentage / Variance Flip (`WARNING/FAIL INV-005 / PG_VARIANCE_DRIFT`)
6. `20` Negative / Impossible Amount (`FAIL INV-003`)

`benchmarks/run_eval.py` must:
- Run **ProofGate offline** across all 120 cases and emit `Recall`, `False Positive Rate`, `P50/P95 Latency (ms)`, and `Determinism (repeatability)`.
- Support an optional `--judge-provider` flag (OpenAI/Anthropic/Gemini/Ollama) to benchmark **LLM-as-a-Judge** side-by-side when the user provides an API key, saving real measured comparisons into `benchmarks/RESULTS.md` (never fabricate unmeasured numbers!).

---

## 3. Acceptance Criteria & Verification

```bash
# 1. Python CLI & unit tests
python -m pytest -v
python -m proofgate.cli validate-policy config/default_policies.yaml

# 2. TypeScript SDK build & test
cd packages/ts-sdk && npm install && npm test && npm run build

# 3. Run offline deterministic benchmark
python benchmarks/run_eval.py --output benchmarks/RESULTS.md
```
- Benchmark target on ProofGate core: `100%` Recall on scoped mutations, `0%` False Positives, `P95 < 15 ms`.
