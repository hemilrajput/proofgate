# 03 — Technical Specification

## 1. Core Domain Models (Pydantic v2 Contracts)

### 1.1 Verification Request (`VerifyRequest`)

```json
{
  "request_id": "req_01JFM8Z2K9X",
  "policy_id": "standard_audit_report",
  "source_data": {
    "invoice_id": "INV-2026-0042",
    "currency": "USD",
    "line_items": [
      { "sku": "SKU-101", "qty": 2, "unit_price": "150.00", "amount": "300.00" },
      { "sku": "SKU-205", "qty": 1, "unit_price": "120.50", "amount": "120.50" }
    ],
    "tax_rate": "0.10",
    "discount_amount": "20.50"
  },
  "ai_output": {
    "format": "json",
    "payload": {
      "cited_invoice_id": "INV-2026-0042",
      "cited_skus": ["SKU-101", "SKU-205"],
      "subtotal": 420.50,
      "tax_amount": 42.05,
      "discount_amount": 20.50,
      "grand_total": 442.05
    }
  },
  "repair": {
    "enabled": false,
    "max_attempts": 2
  }
}
```

### 1.2 Verification Result & Proof Receipt (`VerifyResponse`)

```json
{
  "status": "PASS",
  "idempotency_key": "8f4b2c...e91a",
  "source_hash": "3c91a0...77d1",
  "output_hash": "9a10f2...44b8",
  "policy_hash": "1d04e9...c201",
  "receipt_signature": "sha256:6b8e...91f0",
  "summary": {
    "total_rules_checked": 5,
    "passed": 5,
    "warnings": 0,
    "blocking_failures": 0
  },
  "violations": [],
  "latency_ms": 4.2,
  "verified_at": "2026-12-09T17:45:00Z"
}
```

### 1.3 Violation Record (`RuleViolation`)

When a claim fails an invariant, each failure is isolated to a deterministic `ClaimNode` diff:

```json
{
  "invariant_id": "INV-002",
  "severity": "BLOCKING",
  "error_code": "PG_INVARIANT_MISMATCH",
  "claim_path": "$.grand_total",
  "claimed_value": "490.00",
  "expected_value": "442.05",
  "delta": "47.95",
  "message": "Grand total mismatch: subtotal(420.50) + tax(42.05) - discount(20.50) = 442.05, found 490.00."
}
```

---

## 2. Invariant Policy DSL Specification

Policies are authored in YAML (`config/*.yaml`) and validated at load time before any runtime execution.

### 2.1 Supported Check Types

| `check_type` | Description | Required Fields |
|---|---|---|
| `AST_EXPR` (default) | Evaluates safe mathematical/boolean expression against `claim` and `source` | `expr` |
| `GROUNDING_REF` | Verifies every cited ID/entity in `claim` exists in `FactGraph` | `target_field`, `source_collection` |
| `VARIANCE_CHECK` | Compares percentage delta between two periods against ground truth | `baseline_field`, `current_field`, `claimed_pct_field`, `tolerance` |
| `SCHEMA_INVARIANT` | Checks structural constraints (non-empty arrays, required citations) | `rule` |

### 2.2 Allowed AST Grammar (Strict Allowlist)

Only safe, side-effect-free expressions are permitted by `SafeASTEvaluator`:
- **Literals:** `int`, `float`, `str`, `bool` (converted internally to `Decimal` for arithmetic).
- **Binary Operators:** `+`, `-`, `*`, `/`, `%`.
- **Unary Operators:** `+`, `-`, `not`.
- **Comparisons:** `==`, `!=`, `<`, `<=`, `>`, `>=`, `in`, `not in`.
- **Boolean Ops:** `and`, `or`.
- **Allowlisted Functions:** `abs()`, `round()`, `min()`, `max()`, `sum()`, `len()`, `Decimal()`.
- **Attribute/Index Access:** Restricted exclusively to registered namespaces (`claim`, `source`, `line_items`, `meta`). Access to dunder attributes (`__class__`, `__dict__`, `__globals__`, etc.) raises `PolicySecurityError` immediately at parse time.

---

## 3. Verification Status State Machine

| Status | Meaning | Next Action for Caller |
|---|---|---|
| `PASS` | Zero `BLOCKING` failures (may have `WARNING` items) | Safe to store/deliver AI output with `receipt_signature` |
| `REPAIRED` | Initial output failed, LangGraph surgical patch fixed it, and re-verification passed | Store patched output + both original & final receipt metadata |
| `FAIL` | `BLOCKING` failures found and repair disabled | Reject output; return violations to caller |
| `FAIL_CLOSED` | Repair exhausted `max_attempts` without passing all `BLOCKING` checks | Block delivery; escalate to human review or deterministic fallback template |
| `IN_PROGRESS_LOCKED` | Concurrent identical `idempotency_key` currently holding Redis mutex | Retry after backoff (`Retry-After: 1`) or subscribe to completion |

---

## 4. Standardized Error Codes

| Code | Category | Meaning |
|---|---|---|
| `PG_INVARIANT_MISMATCH` | Verification | Numeric or boolean policy invariant evaluated to `False` |
| `PG_PHANTOM_CITATION` | Grounding | AI output cited an ID/entity absent from `FactGraph` |
| `PG_VARIANCE_DRIFT` | Grounding | Reported percentage growth/change exceeds configured tolerance |
| `PG_MISSING_CLAIM_FIELD` | Extraction | Expected claim path could not be extracted from AI output |
| `PG_POLICY_SYNTAX_ERROR` | Policy | Invalid YAML or unparseable expression |
| `PG_POLICY_SECURITY_ERROR` | Security | Disallowed AST node, dunder access, or unapproved function call |
| `PG_LOCK_CONTENTION` | Concurrency | Redis atomic mutex held by active worker for same `idempotency_key` |
| `PG_REPAIR_EXHAUSTED` | Repair | Bounded surgical repair retries reached limit without valid output |

---

## 5. REST API Contract (FastAPI — Phase 2)

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/v1/verify` | Verify AI output against `source_data` and `policy_id`; optionally run surgical repair |
| `GET` | `/v1/receipts/{idempotency_key}` | Retrieve stored `ProofReceipt` and claim-level violation audit log |
| `POST` | `/v1/policies/validate` | Dry-run compile & security-validate a YAML policy file |
| `GET` | `/health` | Liveness + Redis/PostgreSQL connectivity check |
