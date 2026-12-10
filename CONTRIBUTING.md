# Contributing to ProofGate

Thank you for contributing to ProofGate.

## Ground Rules

- **Generic synthetic fixtures only:** All examples, policies, benchmarks, and tests must use generic synthetic scenarios. Never submit proprietary schemas, internal prompts, or confidential data.
- **No secrets or credentials:** Never commit `.env`, API keys, tokens, or PII. Use `.env.example` for template settings.
- **Security invariants:**
  - Keep policy evaluation strictly inside `SafeASTEvaluator` (`ast.NodeVisitor` allowlist — never introduce `eval()` or `exec()`).
  - Use parameterized SQL queries only in `src/proofgate/ledger/`.
  - Keep core verification math using `decimal.Decimal` and fail closed on missing required claims.

## Local Development

```bash
python -m venv .venv
.venv\Scripts\activate  # On Unix/macOS: source .venv/bin/activate

pip install -e ".[dev,api,ledger,repair]"
python -m pytest tests/unit -v
python benchmarks/run_eval.py --verify-thresholds
```

### TypeScript SDK

```bash
cd packages/ts-sdk
npm ci
npm run typecheck
npm test
```

## Pull Request Checklist

1. Add or update unit tests in `tests/unit/` covering happy path, edge cases, and fail-closed/security behavior.
2. Run `python -m pytest tests/unit -v` and confirm all tests pass with zero skipped assertions.
3. Run `ruff check src tests benchmarks` when `ruff` is installed.
4. Use concise conventional-imperative commit subjects (e.g., `feat(ledger): add redis atomic mutex lock`).

## License

MIT — Copyright (c) 2026 Hemil Rajput.
