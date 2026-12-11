# ProofGate Benchmark Results (`dataset_v1`)

Measured offline on the deterministic 120-case synthetic dataset (`seed=2026`).

## Summary Metrics

| Metric | ProofGate Core |
|---|---|
| Total Cases | 220 |
| Scoped Hallucination Recall | 100.00% (180/180) |
| Clean Baseline False Positives | 0.00% (0/40) |
| Determinism (2-run identical receipts) | 100.00% |
| Mean Latency | 1.021 ms |
| P50 Latency | 0.768 ms |
| P95 Latency | 2.352 ms |

## Category Breakdown

| Category | Total | Exact Match | Accuracy |
|---|---|---|---|
| `clean_baseline` | 20 | 20 | 100.00% |
| `clean_markdown` | 20 | 20 | 100.00% |
| `subtotal_drift` | 20 | 20 | 100.00% |
| `tax_discount_error` | 20 | 20 | 100.00% |
| `tax_rate_error` | 20 | 20 | 100.00% |
| `discount_error` | 20 | 20 | 100.00% |
| `line_item_error` | 20 | 20 | 100.00% |
| `phantom_citation` | 20 | 20 | 100.00% |
| `variance_flip` | 20 | 20 | 100.00% |
| `negative_amount` | 20 | 20 | 100.00% |
| `prose_amount_error` | 20 | 20 | 100.00% |
