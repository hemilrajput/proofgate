# ProofGate Benchmark Results (`dataset_v1`)

Measured offline on the deterministic 120-case synthetic dataset (`seed=2026`).

## Summary Metrics

| Metric | ProofGate Core |
|---|---|
| Total Cases | 120 |
| Scoped Hallucination Recall | 100.00% (100/100) |
| Clean Baseline False Positives | 0.00% (0/20) |
| Determinism (2-run identical receipts) | 100.00% |
| Mean Latency | 0.784 ms |
| P50 Latency | 0.600 ms |
| P95 Latency | 1.458 ms |

## Category Breakdown

| Category | Total | Exact Match | Accuracy |
|---|---|---|---|
| `clean_baseline` | 20 | 20 | 100.00% |
| `subtotal_drift` | 20 | 20 | 100.00% |
| `tax_discount_error` | 20 | 20 | 100.00% |
| `phantom_citation` | 20 | 20 | 100.00% |
| `variance_flip` | 20 | 20 | 100.00% |
| `negative_amount` | 20 | 20 | 100.00% |
