## Summary

<!-- Describe what changed and why. -->

## Type of Change

- [ ] Bug fix
- [ ] New feature / enhancement
- [ ] Documentation or benchmark update
- [ ] Security / CI hardening

## Verification Checklist

- [ ] Added or updated tests in `tests/unit/` (and `tests/integration/` or `packages/ts-sdk/tests/` if applicable)
- [ ] `ruff check src tests benchmarks` passes with zero errors
- [ ] `python -m pytest tests/unit -v` passes with zero skipped tests
- [ ] `python benchmarks/run_eval.py --verify-thresholds` passes (`100%` recall, `0%` false positives, `P95 < 15 ms`)
- [ ] All fixtures, examples, and benchmarks use generic synthetic data only (zero secrets, PII, or proprietary logic)
- [ ] Relevant documentation (`README.md`, `docs/`, `CHANGELOG.md`) updated if behavior changed
