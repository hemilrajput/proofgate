# Contributing to ProofGate

Welcome! ProofGate is an OSS deterministic AI verification engine. All
contributors (human and AI agents) follow the same conventions.

## Ground rules

- **Clean-room OSS boundary:** All code, configs, and test fixtures must remain
  100% generic/synthetic. Never introduce proprietary employer prompts, schemas,
  or business rules.
- **No secrets:** Never commit `.env`, API keys, PII, or credentials. Use
  `.env.example` for sample values; `.env` is gitignored.
- **Parameterized SQL only** in `src/proofgate/ledger/`. No `eval()`/`exec()`
  anywhere; policy expressions go through `SafeASTEvaluator`.

## How to contribute

1. Read [`AGENTS.md`](AGENTS.md), [`docs/CODING_STANDARDS.md`](docs/CODING_STANDARDS.md),
   and [`docs/04_ROADMAP.md`](docs/04_ROADMAP.md).
2. Identify the next incomplete phase under [`docs/phases/`](docs/phases/), read
   its `PHASE_*.md` playbook, and implement the deliverables.
3. Add unit tests in [`tests/unit/`](tests/unit/) covering happy path, edge
   cases, and security/fail-closed behavior.
4. Run `python -m pytest tests/unit -v` — all tests must pass with zero skips.
5. Update [`docs/04_ROADMAP.md`](docs/04_ROADMAP.md) when you complete a milestone.
6. Commit with conventional-imperative subjects (`<= 50` chars), e.g.
   `feat(ledger): add redis atomic mutex lock`.

## Git identity (personal repo)

- `user.name = "Hemil Rajput"`, `user.email = "hemilrajput.2004@gmail.com"`
- Set locally: `git config --local user.name "Hemil Rajput"` and
  `git config --local user.email "hemilrajput.2004@gmail.com"`

## License

MIT — Copyright (c) 2026 Hemil Rajput.
