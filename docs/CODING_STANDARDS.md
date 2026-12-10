# ProofGate Coding Standards, Commenting & Engineering Rules

Every human contributor and AI coding agent (Claude Code, Codex, Cursor, Copilot, Gemini/Antigravity) must follow these conventions so the codebase stays clean, predictable, and review-ready.

---

## 1. Core Design Philosophy

1. **Pure Core, Thin I/O Shell:** Keep verification math, `FactGraphBuilder`, `SafeASTEvaluator`, and `ClaimExtractor` free of network, filesystem, or DB side effects. Isolate Redis, PostgreSQL, HTTP, and LLM calls in dedicated adapter modules (`ledger/`, `api/`, `repair/`).
2. **Simple Over Clever:** Avoid premature abstractions, factory hierarchies, or metaprogramming. One clear module per domain responsibility.
3. **Fail Fast & Fail Closed:** Validate schemas and policies at startup/load time. On missing required fields, malformed rules, or exhausted retries, explicitly raise typed errors (`ProofGateError` subclasses) or return `FAIL` / `FAIL_CLOSED`—never silently pass.
4. **Uniform Handling:** Parameterize variant behaviors via mappings/tables (e.g., `BINARY_OPS`, `COMPARE_OPS` in `ast_eval.py`) rather than sprawling `if/elif` chains.
5. **No Duplicated Logic:** Extract shared helpers (`canonical_json`, `sha256_hex`, `to_decimal`) rather than reimplementing hashing or decimal conversion across modules.

---

## 2. Python Style & Typing (`>=3.11`)

- Always begin modules with `from __future__ import annotations`.
- Type-annotate **all** function parameters and return types.
- Use `pydantic.BaseModel` (v2) for external/API/config contracts and `@dataclass(frozen=True, slots=True)` for immutable internal structures (`FactGraph`).
- Use `decimal.Decimal` (`to_decimal()`) for all financial, tax, discount, and variance computations. Never compare currency values using raw IEEE-754 `float`.
- Line length: `100` characters (`ruff` configured in `pyproject.toml`).
- Keep functions small (`< 45` lines ideally) with shallow nesting and early returns.

---

## 3. Comments & Docstring Standards

| Rule | Standard |
|---|---|
| **Module Docstring** | Required one-liner at top of every `.py` file explaining the module's role. |
| **Public Classes & Functions** | Concise 1-line docstring summarizing behavior and contract. |
| **Inline Comments (`#`)** | **Explain *why*, never *what*.** Only comment non-obvious invariants, security constraints, race-condition guards, or protocol nuances. |
| **Preservation** | Never delete existing unrelated docstrings or comments during edits. |

### Good vs Bad Comment Example

```python
# BAD (restates code)
# Increment attempt counter by 1
attempts += 1

# GOOD (explains why)
# Lua compare-and-delete ensures an expired lock never deletes another worker's mutex
await redis.eval(RELEASE_LOCK_LUA, 1, lock_key, worker_id)
```

---

## 4. Error Handling & Logging

- Raise domain exceptions defined in `src/proofgate/errors.py`:
  - `PolicySyntaxError` (`PG_POLICY_SYNTAX_ERROR`)
  - `PolicySecurityError` (`PG_POLICY_SECURITY_ERROR`)
  - `VerificationEvaluationError` (`PG_MISSING_CLAIM_FIELD`)
- Never write bare `except Exception: pass`. Every `except` block must either re-raise a contextualized `ProofGateError`, emit a structured `RuleViolation`, or return an explicit error response.
- Never log API keys, bearer tokens, raw prompts, or unredacted PII (`email`, `ssn`, `phone`). Log `request_id`, `idempotency_key`, `invariant_id`, `status`, and `latency_ms`.

---

## 5. Security Standards

- **Zero `eval()` / `exec()`:** All dynamic rule expressions must pass through `SafeASTEvaluator` (`src/proofgate/verifier/ast_eval.py`).
- **Parameterized SQL Only:** Never use f-strings or `.format()` inside SQL statements in `src/proofgate/ledger/`.
- **No Hardcoded Secrets:** Read LLM keys, Redis URLs, and Postgres DSNs strictly from environment variables (`.env` is gitignored; provide `.env.example` in Phase 2).
- **Clean-Room Rule:** All fixtures in `tests/`, `config/`, and `benchmarks/` must be synthetic generic examples. Zero proprietary company logic or client data.

---

## 6. Testing Standards

- **Behavior-Focused Test Names:** Name tests after expected behavior (`test_catches_line_item_subtotal_lie_even_if_total_is_self_consistent`), not implementation internals.
- **Fast Unit Tests (`tests/unit/`):** Must run 100% offline with zero external Redis/Postgres/LLM calls (`< 2s` total). Mock/stub external I/O cleanly via protocols.
- **Integration Tests (`tests/integration/`):** Mark with `@pytest.mark.integration` so offline CI and local unit checks stay fast.
- **Zero Relaxed Assertions:** Never mark a failing test as skipped or loosen tolerances just to pass.

---

## 7. Git & PR Conventions

- **Commit Format:** Atomic commits with conventional imperative subject `<= 50` chars:
  - `feat(ledger): add redis atomic mutex lock`
  - `fix(ast): reject nested comprehension bypass`
  - `test(repair): cover max attempt fail-closed flow`
  - `docs(roadmap): mark phase 2 complete`
- **Before Every Commit:** Run `python -m pytest -v` and confirm all tests pass.
