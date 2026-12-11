# 06 — Security, Sandboxing & Clean-Room Boundaries

## 1. Zero-`eval()` Safe AST Evaluator Security

Allowing arbitrary policy expressions in YAML is a classic Remote Code Execution (RCE) risk if implemented via Python `eval()`. ProofGate eliminates this entirely via a strict whitelist `ast.NodeVisitor`:

### Permitted vs Blocked AST Nodes

| AST Node Category | Allowed | Explicitly Blocked (`PolicySecurityError`) |
|---|---|---|
| **Expressions** | `Expression`, `BinOp`, `UnaryOp`, `BoolOp`, `Compare` | `Lambda`, `IfExp` (unless explicitly opted in), `NamedExpr` (`:=`), comprehensions |
| **Operators** | `Add`, `Sub`, `Mult`, `Div`, `Mod`, `Eq`, `NotEq`, `Lt`, `LtE`, `Gt`, `GtE`, `In`, `NotIn`, `And`, `Or`, `Not`, `UAdd`, `USub` | `Pow` (prevents `9**9**9` CPU/DoS), bitwise shifts, `MatMult` |
| **Calls** | Whitelist only: `abs`, `round`, `min`, `max`, `sum`, `len`, `Decimal` | Dynamic calls (`getattr`, `eval`, `exec`, `__import__`, `open`, `compile`), method calls on arbitrary objects |
| **Attributes** | Read-only dot-access on whitelisted context roots (`claim`, `source`, `line_items`, `meta`) | Any attribute starting with `_` (blocks `__class__`, `__mro__`, `__subclasses__`, `__globals__`) |

### Resource Limits
- **Max Expression Length:** 512 characters per invariant rule.
- **Max AST Depth:** 20 nested levels (prevents stack overflow DoS).
- **Division by Zero:** Explicitly raises `PG_INVARIANT_MISMATCH` / evaluation error instead of crashing the worker.

---

## 2. API & Input Hardening

1. **Payload Size Caps:** Default max `VerifyRequest` size `2 MB` to prevent memory exhaustion during canonical JSON hashing.
2. **Parameterized SQL Only:** Every PostgreSQL query in `src/proofgate/ledger/` uses bound `psycopg` parameters (`%s`), zero string interpolation.
3. **No Secret Logging:** Raw LLM prompts, API keys, and sensitive customer records are never logged at `INFO`/`ERROR` levels; logs record `request_id`, `idempotency_key`, `invariant_id`, and timing metrics only.
4. **Optional Field Redaction:** A pre-hash redaction hook masks configured PII keys (e.g., `ssn`, `email`, `phone`) before storing violation snapshots in `claim_violations`.

---

## 3. Clean-Room Open-Source Guarantee (IP Firewall)

ProofGate is developed strictly as an independent, general-purpose open-source verification library:

- **Zero Employer Code or Schemas:** No proprietary company prompts, client schemas, internal table names, or production business rules from any employer may enter this repository.
- **Synthetic Test Data Only:** All fixtures, policies, and benchmark datasets under `tests/`, `config/`, and `benchmarks/` are 100% synthetically generated generic domain scenarios (e.g., standard retail invoices, generic warehouse inventory).
- **Personal Environment Separation:** Developed solely on personal hardware under personal git identity (`Hemil Rajput`).

---

## 4. Repository & Branch Governance

To enforce reviewability and deterministic CI quality gates before code lands on `main`:

- **Protected `main` Branch:** Direct pushes and force-pushes are blocked; changes require a Pull Request with `@hemilrajput` (`CODEOWNERS`) review.
- **Required Passing Status Checks (Strict Up-to-Date):**
  - `Python 3.11`, `Python 3.12`, `Python 3.13` (`ruff` lint + 101 unit/security tests + 220-case benchmark threshold check)
  - `TypeScript SDK (Node 20)`, `TypeScript SDK (Node 22)` (typecheck + Node tests + build)
  - `Integration (Docker)` (PostgreSQL 16 + Redis 7 live concurrency tests)
- **Dependency & Security Hygiene:** Weekly Dependabot scans (`pip`, `npm`, `github-actions`) and private security reporting via `SECURITY.md` and GitHub Security Advisories.
