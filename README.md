# ProofGate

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
├── config/
│   └── default_policies.yaml             # Declarative verification invariants & tolerances
├── src/proofgate/                        # Core Python package (FactGraph, AST Verifier, Engine)
├── tests/                                # Deterministic unit and security tests
├── pyproject.toml                        # Package metadata and dependencies
└── LICENSE                               # MIT License
```

---

## Local Setup

```bash
# Create virtual environment
python -m venv .venv
.venv\Scripts\activate

# Install editable package with dev tools
pip install -e ".[dev]"

# Run verification test suite
python -m pytest -v
```

### Phase 1 Quickstart — `verify()` from Python

```python
from pathlib import Path
from proofgate import (
    AIOutputInput,
    VerificationStatus,
    VerifyRequest,
    load_policy,
    verify,
)

policy = load_policy(Path(__file__).resolve().parents[1] / "config" / "default_policies.yaml")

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

## License

MIT License — Copyright (c) 2026 Hemil Rajput. See [LICENSE](LICENSE).
