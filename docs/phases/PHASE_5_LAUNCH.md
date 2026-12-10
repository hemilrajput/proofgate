# Phase 5 Playbook — CI/CD, Packaging & Public Launch

**Goal:** Production-harden ProofGate with automated CI pipelines, runnable 10-second demo assets, PyPI/npm package readiness, and clean documentation for open-source adoption.

**Prerequisites:** Phase 4 complete (`pytest`, `ts-sdk`, and `benchmarks/run_eval.py` all verified passing).

---

## 1. Exact Target Files to Create / Update

```text
proofgate/
├── .github/
│   └── workflows/
│       └── ci.yml                   # Lint (ruff), Python matrix pytest (3.11-3.13), TS SDK test/build
├── examples/
│   └── catch_and_heal_demo.py       # 10-second runnable terminal demo (colorized diff + Proof Receipt)
├── Dockerfile                       # Multi-stage slim Python 3.12 production container for ProofGate API
├── CONTRIBUTING.md                  # Contributor guide pointing to CODING_STANDARDS.md & clean-room rules
├── CHANGELOG.md                     # v0.1.0 release notes
└── README.md                        # Add verified benchmark table, quickstart examples, and demo output
```

---

## 2. Detailed Deliverables

### 2.1 GitHub Actions CI (`.github/workflows/ci.yml`)
- Trigger on `push` (`main`) and `pull_request`.
- **Job 1 (`python-core`):** Matrix Python `3.11`, `3.12`, `3.13` -> install `.[dev,api]` -> `ruff check src tests benchmarks` -> `python -m pytest tests/unit -v` -> `python benchmarks/run_eval.py --verify-thresholds`.
- **Job 2 (`ts-sdk`):** Node `20` & `22` -> `npm ci` -> `npm run typecheck` -> `npm test` -> `npm run build`.
- **Job 3 (`integration-docker`):** Spin up `postgres:16` and `redis:7` service containers -> run `pytest -m integration -v`.

### 2.2 10-Second Interactive Demo (`examples/catch_and_heal_demo.py`)
Runs out-of-the-box with zero external API keys (uses `FakeRepairProvider` by default, or real Claude/OpenAI/Gemini/Ollama via `--provider` if env key is set):
1. Loads synthetic 15-item e-commerce invoice JSON.
2. Shows an AI draft with an injected `+$50.00` total error and phantom `SKU-999`.
3. Prints ProofGate's `4 ms` interception with exact `RuleViolation` diff table.
4. Executes surgical repair on *only* the two broken nodes -> re-verifies -> prints final SHA-256 `receipt_signature` and token savings vs full prompt retry.

### 2.3 Packaging & Release Readiness
- Verify `python -m build` produces clean `.whl` and `.tar.gz` without stray `.env` or cache artifacts.
- Verify `README.md` accurately displays *only* directly measured benchmark numbers from `benchmarks/RESULTS.md` and working copy-paste quickstarts for Python (`verify()`), HTTP API (`POST /v1/verify`), and TypeScript (`ProofGateClient`).

---

## 3. Launch Verification Checklist

- [x] `ruff check src tests benchmarks` exits `0`
- [x] `python -m pytest tests/unit -v` exits `0` with zero skipped tests (`58 passed`)
- [x] `python examples/catch_and_heal_demo.py` completes cleanly in `< 2s`
- [x] `python benchmarks/run_eval.py --verify-thresholds` achieves `100%` recall and `0%` false positives
- [x] No secrets, `.env`, or proprietary data present in git history
