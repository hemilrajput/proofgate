# ProofGate

[![CI](https://github.com/hemilrajput/proofgate/actions/workflows/ci.yml/badge.svg)](https://github.com/hemilrajput/proofgate/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**Deterministic AI Output Verification & Audit Proof Engine**

ProofGate sits between any LLM (Claude, OpenAI, local models) and your production database or users. Instead of trusting "LLM-as-a-Judge" heuristics, ProofGate extracts structured claims from AI outputs and verifies every number, calculation, citation, and invariant deterministically against your ground-truth source data—producing a cryptographically hashed **Audit Proof Receipt** and surgically repairing only failed sections.

---

## Why ProofGate Exists

| Approach | How It Works | Failure Mode |
|---|---|---|
| **Prompt Engineering** | Ask the LLM politely not to hallucinate | Non-deterministic; fails silently under edge cases |
| **LLM-as-a-Judge** | Ask a second LLM to grade the first LLM | Slow, expensive, and both LLMs can miss arithmetic/schema errors |
| **ProofGate (Deterministic)** | Ground-Truth Graph + Safe AST Rule Engine + Atomic Ledger + Surgical Node Repair | **100% deterministic verification** with reproducible audit proofs and minimal token repair cost |

---

## Architecture Overview

```mermaid
flowchart LR
    A["Raw Source Data (DB / JSON)"] --> B["Ground-Truth Fact Graph"]
    C["LLM Output (Report / JSON / Markdown)"] --> D["Structured Claim Extractor"]
    B --> E["Zero-LLM AST & Invariant Verifier"]
    D --> E
    E -->|Pass| F["SHA-256 Proof Receipt + Redis/PG Ledger"]
    E -->|Fail Nodes| G["LangGraph Surgical Patcher"]
    G --> E
```

---

## Repository Structure

```text
proofgate/
├── .github/
│   ├── workflows/ci.yml                  # Python 3.11-3.13, Node 20/22 TS SDK & Docker integration CI
│   ├── CODEOWNERS                        # Maintainer review ownership (@hemilrajput)
│   ├── dependabot.yml                    # Weekly pip, npm, and GitHub Actions dependency updates
│   ├── PULL_REQUEST_TEMPLATE.md          # Verification, security & clean-room PR checklist
│   └── ISSUE_TEMPLATE/                   # Structured bug report & feature request templates
├── benchmarks/                           # 120-case synthetic dataset, eval runner & results
├── config/
│   └── default_policies.yaml             # Declarative verification invariants & tolerances
├── docs/                                 # Architecture, specs, ledger DDL, security & phase playbooks
├── examples/                             # Runnable 10-second catch-and-heal demo
├── migrations/                           # PostgreSQL audit ledger DDL
├── packages/ts-sdk/                      # @proofgate/sdk typed TypeScript client
├── src/proofgate/                        # Core engine, extractor, ledger, repair, CLI & API
├── tests/                                # Unit, security, and Docker integration tests
├── CHANGELOG.md                          # Release history
├── CONTRIBUTING.md                       # Local dev setup, test & PR workflow rules
├── SECURITY.md                           # Vulnerability disclosure & security invariants
├── docker-compose.yml                    # Local Postgres 16 + Redis 7 + API dev stack
├── Dockerfile                            # Slim production API image
├── pyproject.toml                        # Package metadata and dependencies
└── LICENSE                               # MIT License
```

---

## Local Setup

```bash
# Create virtual environment
python -m venv .venv
.venv\Scripts\activate

# Install package with dev and service extras
pip install -e ".[dev,api,ledger,repair]"

# Run unit verification test suite
python -m pytest tests/unit -v
```

### Python Quickstart (`verify()`)

```python
from pathlib import Path
from proofgate import (
    AIOutputInput,
    VerificationStatus,
    VerifyRequest,
    load_policy,
    verify,
)

policy = load_policy(Path("config/default_policies.yaml"))

req = VerifyRequest(
    request_id="req_quickstart_1",
    policy_id="standard_audit_report",
    source_data={
        "invoice_id": "INV-2026-0042",
        "currency": "USD",
        "line_items": [
            {"sku": "SKU-101", "qty": 2, "unit_price": "150.00", "amount": "300.00"},
            {"sku": "SKU-205", "qty": 1, "unit_price": "120.50", "amount": "120.50"},
        ],
        "tax_rate": "0.10",
        "discount_amount": "20.50",
    },
    ai_output=AIOutputInput(
        format="json",
        payload={
            "cited_invoice_id": "INV-2026-0042",
            "cited_skus": ["SKU-101", "SKU-205"],
            "subtotal": 420.50,
            "tax_amount": 42.05,
            "discount_amount": 20.50,
            "grand_total": 442.05,
        },
    ),
)

resp = verify(req, policy)
assert resp.status == VerificationStatus.PASS
assert resp.summary.blocking_failures == 0
print(f"idempotency_key={resp.idempotency_key}")
print(f"receipt_signature={resp.receipt_signature}")
```

---

## Benchmarks

Measured offline on the deterministic 120-case synthetic dataset (`seed=2026`):

| Metric | ProofGate Core |
|---|---|
| Total Cases | 120 |
| Scoped Hallucination Recall | 100.00% (100/100) |
| Clean Baseline False Positives | 0.00% (0/20) |
| Determinism (2-run identical receipts) | 100.00% |
| Mean Latency | 0.647 ms |
| P50 Latency | 0.429 ms |
| P95 Latency | 1.177 ms |

Full results: [`benchmarks/RESULTS.md`](benchmarks/RESULTS.md) |
Generator: [`benchmarks/generate_dataset.py`](benchmarks/generate_dataset.py) |
Eval runner: [`benchmarks/run_eval.py`](benchmarks/run_eval.py)

---

## Quickstarts — every interface

### Python library (`verify()`)

See the Python quickstart above.

### HTTP API (`POST /v1/verify`)

```bash
# Start the service
docker compose up -d

# Verify an AI output
curl -X POST http://localhost:8000/v1/verify \
  -H "Content-Type: application/json" \
  -d '{
    "request_id": "req_http_1",
    "policy_id": "default_policies",
    "source_data": {
      "invoice_id": "INV-1",
      "line_items": [{"sku": "SKU-1", "amount": "100.00"}],
      "discount_amount": "0.00"
    },
    "ai_output": {
      "format": "json",
      "payload": {
        "cited_invoice_id": "INV-1",
        "cited_skus": ["SKU-1"],
        "subtotal": 100.00,
        "tax_amount": 10.00,
        "discount_amount": 0.00,
        "grand_total": 110.00
      }
    }
  }'
```

### TypeScript SDK (`@proofgate/sdk`)

```ts
import { ProofGateClient } from "@proofgate/sdk";

const client = new ProofGateClient({ baseUrl: "http://localhost:8000" });
const receipt = await client.verify({
  request_id: "req_ts_1",
  policy_id: "default_policies",
  source_data: {
    invoice_id: "INV-1",
    line_items: [{ sku: "SKU-1", amount: "100.00" }],
    discount_amount: "0.00",
  },
  ai_output: {
    format: "json",
    payload: {
      cited_invoice_id: "INV-1",
      cited_skus: ["SKU-1"],
      subtotal: 100.00,
      tax_amount: 10.00,
      discount_amount: 0.00,
      grand_total: 110.00,
    },
  },
});
console.log(receipt.status); // "PASS"
```

Build the SDK: `cd packages/ts-sdk && npm ci && npm run build`.

---

### 10-second catch & heal demo

```bash
python examples/catch_and_heal_demo.py
```

Runs out-of-the-box with zero API keys (`FakeRepairProvider`), injects a `+$50.00` total error and a phantom `SKU-999` citation into a 15-item invoice, prints the `RuleViolation` diff table, surgically repairs only the two broken nodes, and emits the final SHA-256 `receipt_signature`. Completes in < 2s.

---

## Documentation

- [Problem & Vision](docs/01_PROBLEM_AND_VISION.md) — Why deterministic verification beats prompt wrappers.
- [System Architecture](docs/02_ARCHITECTURE.md) — End-to-end 4-engine design, concurrency safety, and repair loop.
- [Technical Specification](docs/03_SPECIFICATION.md) — Claim schemas, Safe AST DSL, error codes, and REST API contracts.
- [Build Roadmap](docs/04_ROADMAP.md) — Milestone plan from core engine through CI & release.
- [Data Model & Ledger](docs/05_DATA_MODEL_AND_LEDGER.md) — PostgreSQL DDL, Redis `NX PX` + Lua mutex, and SHA-256 receipts.
- [Security & Boundaries](docs/06_SECURITY_AND_BOUNDARIES.md) — Zero-`eval()` AST sandbox, PII redaction, and clean-room IP boundaries.
- [Benchmarks & Demo](docs/07_BENCHMARKS_AND_DEMO.md) — 120-case synthetic dataset methodology and launch evaluation.
- [Coding Standards](docs/CODING_STANDARDS.md) — Typing, docstrings, error handling, security, and testing rules.
- [Phase Playbooks](docs/phases/README.md) — Milestone-by-milestone engineering blueprints.

---

## Contributing & Security

- Contribution workflow, branch rules, and testing requirements: [CONTRIBUTING.md](CONTRIBUTING.md)
- Vulnerability reporting and AST/ledger security guarantees: [SECURITY.md](SECURITY.md)

---

## License

MIT License — Copyright (c) 2026 Hemil Rajput. See [LICENSE](LICENSE).
