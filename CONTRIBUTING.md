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

## Pull Request & Branch Rules

`main` is a protected branch—do not push directly to `main` once branch protection is enabled:

1. Branch from `main` using a scoped prefix (`feat/*`, `fix/*`, `docs/*`, `chore/*`).
2. Add or update unit tests in `tests/unit/` covering happy path, edge cases, and fail-closed/security behavior.
3. Run `python -m pytest tests/unit -v`, `ruff check src tests benchmarks`, and `python benchmarks/run_eval.py --verify-thresholds` locally.
4. Open a Pull Request using `.github/PULL_REQUEST_TEMPLATE.md`; all 6 CI checks (`Python 3.11`, `Python 3.12`, `Python 3.13`, `TypeScript SDK (Node 20)`, `TypeScript SDK (Node 22)`, `Integration (Docker)`) and code-owner review (`@hemilrajput`) must pass before merge.
5. Use concise conventional-imperative commit subjects (e.g., `feat(ledger): add redis atomic mutex lock`).

## License

MIT — Copyright (c) 2026 Hemil Rajput.
