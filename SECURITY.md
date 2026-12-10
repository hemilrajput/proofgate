# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `0.1.x` | Yes |

## Reporting a Vulnerability

Please report security vulnerabilities responsibly through GitHub Security Advisories rather than opening a public issue:

- https://github.com/hemilrajput/proofgate/security/advisories/new

Include reproduction steps, affected component (`SafeASTEvaluator`, API endpoint, SQL ledger, or SDK), and potential impact. Reports are reviewed promptly and patched via private advisories before public disclosure.

## Built-In Security Guarantees

1. **Zero-`eval()` Policy Execution:** `SafeASTEvaluator` (`src/proofgate/verifier/ast_eval.py`) parses YAML policy expressions via Python's `ast.parse(..., mode="eval")` and enforces a strict `ast.NodeVisitor` allowlist (`MAX_EXPR_LENGTH = 512`, `MAX_AST_DEPTH = 20`, no `Pow`, no `_*` attribute access, no arbitrary calls).
2. **Parameterized SQL & PII Redaction:** `PostgresLedger` (`src/proofgate/ledger/postgres.py`) uses parameterized `psycopg` queries exclusively and masks sensitive claim paths (`email`, `ssn`, `phone`, `token`, `password`, `secret`) before persistence.
3. **API Hardening:** `POST /v1/verify` enforces a configurable `2 MB` body cap (`413`) and an alphanumeric/`_`/`-` allowlist on `policy_id` to prevent path traversal.
4. **Prompt Injection Isolation:** `build_surgical_repair_prompt` isolates untrusted AI outputs inside explicit boundary delimiters and keeps `VerifierEngine` as the sole pass/fail authority.
