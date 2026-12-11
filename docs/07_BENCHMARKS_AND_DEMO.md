# 07 — Synthetic Benchmarks & Public Demo Plan

To prove ProofGate's value objectively—without hand-waving—Phase 4 delivers a reproducible benchmark suite comparing **ProofGate Deterministic Verification** against **LLM-as-a-Judge** across controlled synthetic failure modes.

---

## 1. Synthetic Evaluation Dataset (`benchmarks/dataset_v1.jsonl`)

220 deterministically generated test cases split evenly across 11 categories (20 cases each):

| Category | Mutation Injected | Expected Outcome |
|---|---|---|
| **Clean Baseline** | Zero errors; exact math & valid IDs | `PASS` (0 false positives) |
| **Clean Markdown** | Zero errors in Markdown format, incl. prose total | `PASS` (0 false positives) |
| **Subtotal / Sum Drift** | Subtotal off by `$0.50` to `$150.00` from line items | `FAIL` (`INV-001`) |
| **Tax / Discount Equation Error** | `grand_total` miscalculated vs tax/discount | `FAIL` (`INV-002`) |
| **Tax Rate Error** | Wrong `tax_amount`, self-consistent `grand_total` | `FAIL` (`INV-006`) |
| **Discount Error** | Wrong `discount_amount`, self-consistent `grand_total` | `FAIL` (`INV-007`) |
| **Line Item Error** | One table row amount wrong, subtotal consistent | `FAIL` (`INV-008`) |
| **Prose Amount Error** | Markdown prose claims a wrong standalone amount | `FAIL` (`INV-009`) |
| **Phantom Entity Citation** | Narrative or JSON cites non-existent SKU / Order ID | `FAIL` (`INV-004` / `PG_PHANTOM_CITATION`) |
| **Percentage / Variance Flip** | Ground truth dropped `-12.4%`, AI reports `+12.4%` or wrong % | `FAIL` (`INV-005` / `PG_VARIANCE_DRIFT`) |
| **Negative / Impossible Constraint** | Negative billed quantity or discount > subtotal | `FAIL` (`INV-003`) |

---

## 2. Target Evaluation Metrics

| Metric | Target for ProofGate Core | Why It Matters |
|---|---|---|
| **Hallucination Catch Rate (Recall)** | `100%` on scoped rule classes | Zero missed arithmetic or phantom-ID lies |
| **False Positive Rate** | `0%` on Clean Baseline | Never blocks valid reports |
| **Verification Latency (P95)** | `< 15 ms` (core) / `< 35 ms` (API + Ledger) | Negligible overhead vs multi-second LLM calls |
| **Repair Token Savings** | `>= 60%` fewer tokens vs full prompt retry | Only repairs failed ClaimNodes, not whole document |
| **Deterministic Repeatability** | `100%` identical across 100 runs | Zero stochastic flake |

---

## 3. Public Launch Demo Scenario ("Catch & Heal in 10 Seconds")

The interactive CLI/video demo showcases a realistic e-commerce financial close report:

1. **Input:** Raw JSON invoice snapshot (15 SKUs, subtotal `$1,480.00`, 8% tax `$118.40`, total `$1,598.40`).
2. **Flawed AI Draft:** AI accurately summarizes prose and 14 SKUs, but hallucinates `grand_total: $1,648.40` (`+$50.00` error) and cites phantom `SKU-999`.
3. **ProofGate Intercept (`4 ms`):** Blocks delivery, logs `INV-002` and `INV-004` diffs, acquires Redis lock.
4. **Surgical Repair:** Sends *only* the two broken nodes + ground truth to repair node -> outputs corrected `$1,598.40` and valid SKU list.
5. **Final Output:** Passes verification (`status: REPAIRED`), writes SHA-256 `receipt_signature` to PostgreSQL, and prints side-by-side latency & token cost comparison.
