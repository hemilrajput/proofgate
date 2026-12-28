# ProofGate Improvement Report

**Reviewed:** 2026-12-14 (two passes) · **Version:** v0.3.0 (`56ad0e6`)
**Scope:** all of `src/proofgate/**`, `config/` (default policy + 5 packs), `migrations/`, `benchmarks/`, `packages/ts-sdk/`, `Dockerfile`, `docker-compose.yml`, CI, tests, and design docs.

This is a backlog of verified issues, ordered by priority. **Reproduced** means the behavior was confirmed by running code against the current tree. The scripts are in [Reproduction scripts](#reproduction-scripts) and can be turned into regression tests. **Code-confirmed** means it was verified by reading the code path end to end but not executed (for example, it needs Docker or a live database). Line numbers refer to `56ad0e6`.

> **Status 2026-12-28:** all P0 items are fixed, with regression tests in `tests/unit/`. The text below describes the code as reviewed; see [04_ROADMAP.md](04_ROADMAP.md) for what remains open.

## Summary

| Priority | Meaning | Count |
|---|---|---|
| **P0** | Wrong verdict, crash/DoS, fail-open, or a deployment that doesn't start | 9 |
| **P1** | Concurrency, durability, trust, privacy, production readiness | 17 |
| **P2** | Performance and policy design | 5 |
| **P3** | Developer experience, docs, polish | 14 |

**Test suite at time of review:** `python -m pytest -v` → 107 passed, 1 failed, 2 errors. All three non-passing results are the Docker integration tests (P3-1).

**Main finding:** The core idea is sound. The AST evaluator rejects every escape attempt tried in this review, `Decimal` math is used consistently, and the fail-closed defaults are correct. The problems are at three edges:

1. **Markdown extraction** produces both false negatives (P0-1, P1-17) and false positives (P0-7, P1-16), and can be used to crash or stall the service (P0-2, P0-3).
2. **Policy semantics** fail open in several places: unimplemented check types, `when_present` hiding invalid values, and packs that never compare against the source data (P0-4, P2-4).
3. **The service layer** has bugs in key handling, locking, and the shared DB connection that undercut the "exactly-once, immutable, signed" promises (P0-5, P0-6, P1-1 to P1-4, P1-9 to P1-11).

The benchmark reports 100% recall and 0% false positives, but its Markdown cases only use one narrow format, so none of these edges are exercised (P3-3).

---

## P0: Critical

### P0-1. A lying Markdown report passes when a metric appears twice (false negative) · Reproduced

- **Where:** `src/proofgate/extractor/markdown.py:121-131` (`claims[label] = parsed`)
- **What happens:** Each recognized label is stored in a dict, so a later line overwrites an earlier one, and the earlier value is never verified.
- **Evidence:** `- Grand total: $999.00` followed by a correct block that includes `- Grand total: $442.05` → **PASS**, zero violations.
- **Fix:** Collect every occurrence per label (with line spans). If values disagree, emit a blocking `PG_CONFLICTING_CLAIM` violation (new `ErrorCode`) pointing at both lines. Use the single value only when all occurrences agree.
- **Tests:** a conflicting duplicate → FAIL; an identical duplicate → PASS; cover every mapped label.
- **Effort:** S–M

### P0-2. One request can stall the whole API (quadratic regex + CPU work on the event loop) · Reproduced

- **Where:** `extractor/markdown.py:48` (`_KV_LINE = ^(?:\s*[-*•]?\s*)(.*?):\s*(.*?)\s*$`); `api/app.py:281` (`verify(...)` called synchronously inside `async def`); `repair/graph.py` (sync `VerifierEngine.verify` inside the async loop)
- **What happens:** The lazy `(.*?)` followed by `\s*$` backtracks quadratically on a line with a long run of interior whitespace. Measured on the regex alone: **20,000 characters → 2.4–5.9 s** across runs (doubling the length roughly quadruples the time); the full `verify()` took 0.18 s, 0.71 s, and 2.27 s for 5k, 10k, and 20k characters. The API accepts 2 MB payloads, so one request with a ~1 MB line would take hours of CPU. Because `verify()` runs directly on the asyncio event loop, **every other request on that worker stalls at the same time**.
- **Fix:**
  1. Replace the regex with a linear one, e.g. `^\s*[-*•]?\s*([^:\n]*?):(.*)$`, then `.strip()` both groups in Python (this candidate measured ~0 ms on the same input). Review the other patterns for the same issue.
  2. Cap the length of each line before regex scanning (e.g. 4 KB, longer lines are skipped and reported as an extraction warning).
  3. Run the CPU-bound work with `await anyio.to_thread.run_sync(verify, ...)` (or a process pool) so the event loop stays responsive.
- **Tests:** a property/perf test where a 200 KB single line extracts in under 100 ms; an API test where a slow verify doesn't block `/health`.
- **Effort:** S

### P0-3. A Markdown value crashes the verifier with an uncaught `decimal.Overflow` · Reproduced

- **Where:** `verifier/ast_eval.py:279-284` (catches only `ZeroDivisionError`, `DivisionByZero`, `TypeError`, `InvalidOperation`); `extractor/markdown.py:206-208` (`Decimal(candidate)` accepts exponent notation)
- **What happens:** `- Subtotal: 9.9E+999999` plus `- Tax: 9.9E+999999` makes `claim.subtotal + claim.tax_amount` raise `decimal.Overflow`. That isn't a subclass of `InvalidOperation`, so it escapes the engine. The library call raises, the CLI prints a traceback, and the API returns a 500. The exception is triggered by **LLM-controlled text**. Related: the extractor also accepts `4.205E+2` as a valid money figure (Reproduced: PASS).
- **Fix:**
  1. In the evaluator, catch `decimal.DecimalException` (or `ArithmeticError`) and convert it to `VerificationEvaluationError`. Do the same in `_safe_within` and `_safe_all_within`.
  2. Evaluate inside a local `decimal.localcontext()` with explicit precision and `Emax`/`Emin` bounds.
  3. Reject exponent notation and values above a sane magnitude (e.g. `abs(x) < 1e18`) in `_parse_value` and `to_decimal`.
  4. As a final safety net, `VerifierEngine.verify` should turn any unexpected exception from one rule into a blocking violation for that rule instead of failing the whole run.
- **Effort:** S

### P0-4. Policy semantics fail open · Reproduced

- **(a) `SCHEMA_INVARIANT` is accepted but never runs.** `CheckType.SCHEMA_INVARIANT` exists (`models.py:30`), the loader accepts it, and `engine.py:413` returns `([], False)`. A policy made only of such rules returns **PASS with `total_rules_checked=0`**.
- **(b) `when_present: true` hides invalid values, not just missing fields.** `engine.py:199-201` skips the rule on *any* `VerificationEvaluationError`, including type errors and failed arithmetic. With `sql_analytics.yaml`, `total_revenue: "a lot"` → **PASS**.
- **(c)** A policy that checks zero rules still returns PASS. There is no minimum-coverage guard.
- **Fix:**
  - The loader rejects check types the engine doesn't implement (or implement `SCHEMA_INVARIANT`).
  - `when_present` should skip only when a *referenced field is absent*. Introduce `MissingFieldError(VerificationEvaluationError)` and skip on that subclass only; type and arithmetic errors still fail.
  - Optionally return FAIL (or a warning) when `total_rules_checked == 0`, controlled by a policy flag such as `require_min_rules`.
- **Effort:** S

### P0-5. The API never applies Ed25519 receipt signing · Reproduced

- **Where:** `api/app.py:130` (the `global` statement) and `:142`
- **What happens:** `signing_private_key_pem` is missing from `lifespan()`'s `global` statement, so the loaded key only exists as a local variable. The module-level value stays `None` and `ed25519_signature` is always `null`. The `# noqa: F841` hid the lint that would have caught this. The unit tests didn't catch it either, because they set module globals directly and never run `lifespan` (P3-12).
- **Fix:** Add it to `global`, or better, move all service handles to an `AppState` on `app.state`. Add a test that runs the real lifespan with fake Redis/PG and checks that the signature exists and verifies.
- **Effort:** XS + S (test)

### P0-6. The Docker image and any non-editable install can't start the API · Reproduced (wheel install) / Code-confirmed (Docker)

- **Where:** `api/app.py:122-125` (`Path(__file__).resolve().parents[3] / "migrations"`)
- **What happens:** The path only resolves correctly in an editable source checkout. A non-editable `pip install .` resolved it to `<site-packages parent>/migrations/001_init_ledger.sql`, which doesn't exist, and the wheel contains no `.sql` files at all. In the `Dockerfile`, the package is installed under `/install/lib/python3.12/site-packages`, so `parents[3]` is `/install/lib/python3.12` and startup fails with `FileNotFoundError`. `docker-compose.yml` mounts `.:/app` but still imports from `/install`. CI never catches this because the integration job runs `uvicorn` from an editable install and never starts the image.
- **Fix:** Ship migrations as package data (`src/proofgate/ledger/migrations/*.sql`), load them with `importlib.resources`, and add a CI job that runs `docker build` and checks `/health` with `docker compose up`.
- **Effort:** S

### P0-7. Correct Markdown line-item tables fail INV-008 (false positives) · Reproduced

- **(a) Table cells are never parsed as numbers** (`markdown.py:163-166`): `'$300.00'` stays a string. `engine.py:324-326` then `continue`s before marking the SKU as matched, so every source row is reported as "missing from the claim output" (the wrong error).
- **(b) Column matching depends on column order** (`engine.py:79-96`): with `| SKU | Qty | Unit Price | Line Total |`, `"unit price"` matches `"price"` before `"line total"`, so the unit price is compared against the source amount.
- **Fix:** Parse cells with `_parse_value` (keep the raw text for provenance). Normalize headers and resolve by candidate priority (`amount` > `line_total` > `total` > `price`, and never `unit_price` for an amount). Report an unparseable amount as a mismatch on that row instead of skipping it.
- **Effort:** S

### P0-8. Repair merge accepts changes outside the failing fields

- **Where:** `repair/graph.py:287-306`; `repair/provider.py:159-160`
- **What happens:**
  - JSON patches can change any key or add new ones. "Do not invent fields" is only a prompt instruction, and the monotonicity check only compares blocking invariant IDs, so edits to fields no rule covers are certified as `REPAIRED`.
  - Unparseable LLM output becomes `{"raw": text}` and is merged in as a `raw` field.
  - For Markdown, a string patch replaces the **whole document**. This contradicts the documented byte-for-byte preservation of passing sections, and the extractor's `source_spans` are never used.
- **Fix:** Allow only keys that appear in the current violations' `claim_path`s. Treat `{"raw": …}` as a rejected attempt. For Markdown, take line-span replacements and splice them in using `source_spans`, rejecting edits outside the failing spans.
- **Effort:** M

### P0-9. Markdown repair with real LLMs asks for JSON but treats the reply as Markdown

- **Where:** `repair/provider.py:136-143` (prompt) and `:147-148`
- **What happens:** One prompt is shared by every format and always says "Return valid JSON patches keyed by claim_path". For Markdown, the raw reply (JSON, often inside a code fence) becomes the new report. Tests pass only because `FakeRepairProvider` returns prepared strings.
- **Fix:** Use format-specific prompts and parsers, strip code fences, and add contract tests that run each adapter's prompt-and-parse path against recorded responses.
- **Effort:** S–M

---

## P1: Concurrency, durability, trust, privacy, production readiness

### P1-1. One Postgres connection is shared by every request, and it never reconnects · Code-confirmed

- **Where:** `api/app.py:137-138`; `ledger/postgres.py:26-50`
- **What happens:** All requests share a single `AsyncConnection` in autocommit mode. While one request is awaiting inside `async with conn.transaction()`, other coroutines' statements on the same connection run **inside that transaction**. If it rolls back, another request's already-acknowledged ledger write is lost too, which breaks "write-before-deliver". Throughput is also limited to one connection. If Postgres restarts, the connection stays dead: every request returns 500 until the process restarts, and `/health` reports degraded but nothing recovers it.
- **Fix:** Use `psycopg_pool.AsyncConnectionPool` with `check=` health checks. Hold one pooled connection per `save_receipt`/`get_receipt` call, with the transaction on that connection.
- **Effort:** S–M

### P1-2. The idempotency key ignores the repair settings, so repair can be skipped for good · Code-confirmed

- **Where:** `api/app.py:232-249`
- **What happens:** The key is `sha256(source_hash:output_hash:policy_hash)`. If a client first calls with `repair.enabled=false` and gets FAIL, a later call with `repair.enabled=true` hits the Redis or Postgres replay and gets the **old FAIL without any repair attempt**. Because Postgres keeps it, this lasts forever. The same applies to `FAIL_OPEN` vs `FAIL_CLOSED`.
- **Fix:** Include a canonical hash of the repair config in the request key (`…:repair_hash`), or replay only when the stored run used the same repair settings.
- **Effort:** S

### P1-3. Repeating a repaired request re-invokes the LLM after the cache expires

- **Where:** `api/app.py:240-249, 309-311`; `ledger/postgres.py:135-137, 166`
- **What happens:** A `REPAIRED` receipt is stored under the repaired payload's key, but lookups use the original request key. After the 1-hour Redis TTL, the same request misses both, runs repair again (another paid LLM call, possibly a different result), and writes a second `audit_runs` row. `docs/05_DATA_MODEL_AND_LEDGER.md:26` promises this can't happen.
- **Fix:** Add a `request_key` column (indexed) and look up by either key. Pairs with P1-2.
- **Effort:** S

### P1-4. Locking: no re-check after acquiring the lock, no TTL renewal, and a foreign-key race in `save_receipt` · Code-confirmed

- **Where:** `api/app.py:240-258`; `ledger/postgres.py:135-140, 152-204`
- **What happens:**
  - Cache and ledger are checked *before* taking the lock and not again after. A request that missed the cache while another worker was finishing can then take the freed lock and run verification (and repair) again. It returns a response that differs from the stored one, and `save_receipt` silently keeps the old row.
  - The lock TTL is fixed (15 s, or 120 s for repair) and never renewed. Repair with up to 5 slow LLM calls can outlive it and let a second worker in.
  - `save_receipt` checks for an existing row *outside* its transaction, then runs `INSERT … ON CONFLICT DO NOTHING` and inserts violation rows against the new `run_id` anyway. If a concurrent worker inserted first, those violation inserts break the foreign key and the request returns 500.
- **Fix:** Re-check Redis and Postgres right after acquiring the lock. Renew the lock periodically while work is running (a Lua script that extends the TTL only if the value still matches). Use `INSERT … ON CONFLICT DO NOTHING RETURNING id` and insert violations only when an id comes back.
- **Effort:** S–M

### P1-5. An unknown `REPAIR_PROVIDER` silently uses the fake provider
- **Where:** `api/app.py:99-101`. **Fix:** fail at startup, and log a warning when `fake` is set explicitly. **Effort:** XS

### P1-6. A missing policy returns 422 instead of 404 · Reproduced
- **Where:** `verifier/policy.py:41-42` raises `PolicySyntaxError`, so `api/app.py:213-214` (`except FileNotFoundError`) can never run. **Fix:** a `PolicyNotFoundError` subclass mapped to 404. **Effort:** XS

### P1-7. Policy packs can't be used through the API · Code-confirmed
- **Where:** `api/app.py:55, 206-210`. The policy path is `POLICY_DIR/{policy_id}.yaml` and `policy_id` must match `^[A-Za-z0-9_-]+$`, so `config/packs/*.yaml` can't be reached (no `/` allowed). Only `default_policies` works out of the box.
- **Fix:** Load a registry at startup from `POLICY_DIR` and `POLICY_DIR/packs`, keyed by file stem (or by a declared `policy_id` field), and reject collisions. Add `GET /v1/policies` to list them. This also fixes P2-1. **Effort:** S

### P1-8. Dependency extras don't match the code
- **Where:** `pyproject.toml:33-36`; `repair/provider.py:78, 178, 217`; `README.md:32`
- **What happens:** The `repair` extra installs `langgraph` (never imported anywhere in `src/`) and `httpx`, but **not** `openai`, `anthropic`, or `google-genai`, which the adapters import lazily. `REPAIR_PROVIDER=openai` therefore fails with `ImportError` (500) on the first repair. The README diagram says "LangGraph Surgical Patcher", but the graph is plain Python.
- **Fix:** Add per-vendor extras `repair-openai`, `repair-anthropic`, `repair-gemini`. Drop `langgraph`, or actually use it. Check at startup that the selected provider's SDK can be imported. Fix the README. **Effort:** XS–S

### P1-9. The ledger is called "immutable" but nothing enforces it
- **Where:** `migrations/001_init_ledger.sql`. No trigger or permission blocks `UPDATE`/`DELETE`, the foreign key is `ON DELETE CASCADE`, and `prev_receipt_hash` is never written (so there is no hash chain).
- **Fix:** Migration `002` with blocking triggers, `ON DELETE RESTRICT`, a filled-in hash chain (written under an advisory lock), and `proofgate ledger verify-chain`. **Effort:** M

### P1-10. Receipts read back from the ledger differ from the original response
- **Where:** `ledger/postgres.py:247-264` vs `verifier/engine.py:129-161`. `coverage`, `repair_lineage`, and `repaired_output` are lost on replay. `passed` is calculated differently (engine: `rules_checked - distinct failed ids`; ledger: `rules_checked - blocking_failures`), so any run with warnings returns a different summary.
- **Fix:** Store the canonical receipt in a `receipt_json JSONB` column and return it as-is. Use one definition of `passed`. **Effort:** S–M

### P1-11. The Ed25519 signature doesn't cover the verdict details
- **Where:** `crypto.py:36-47`. Only the key, status, hashes, and timestamp are signed. Violations, summary, coverage, and lineage can be edited without breaking the signature.
- **Fix:** Sign the canonical whole receipt (minus the signature fields) and add a `signature_version` field. **Effort:** S

### P1-12. PII redaction misses the violation message, and the repair prompt sends whole line items to the LLM · Reproduced (redaction)
- **Where:** `ledger/postgres.py:72-85`; `repair/graph.py:184-189`
- **What happens:** `_redact_violation` masks only `claimed_value`. For `$.cited_email`, the stored `message` still contains `'jane@example.com'`. Separately, `_extract_failed_nodes` sends `fact_graph.line_items` with every field to a third-party LLM, even though the docstring calls it a minimal slice.
- **Fix:** Redact `message` and `expected_value` too (or build messages without raw values and keep the values only in redactable fields). Send only an allowlist of fields per error code. **Effort:** S

### P1-13. The source code has no logging, and some errors are swallowed
- **Where:** no `logging` import anywhere in `src/`; `api/app.py:376-385, 318-320`. This breaks the "zero silent `except`" rule and the logging contract in `docs/06_SECURITY_AND_BOUNDARIES.md:27`.
- **Fix:** Module loggers; `logger.exception` on the 500 and health paths; `request_id` and `idempotency_key` on every log record. **Effort:** S

### P1-14. The API has no authentication or rate limiting
- **Where:** all routes. Anyone who can reach the service can write to the ledger, trigger paid LLM calls, and read any receipt.
- **Fix:** Optional `PROOFGATE_API_KEYS` (constant-time comparison), a per-key limit on concurrent repairs, and documentation for running behind a proxy. **Effort:** S

### P1-15. LLM adapters: outdated defaults and incomplete token budgets
- **Where:** `repair/provider.py:64, 166, 186, 205, 217, 228-229`; `api/app.py:87-97`; `.env.example:16-18`
- **What happens:** The default models (`gpt-4o-mini`, `claude-3-haiku-20240307`, `gemini-1.5-flash`) are outdated. Anthropic `max_tokens=1024` is hardcoded and cuts off Markdown repairs. Gemini always reports 0 tokens, so `repair.max_tokens` is never enforced for it. The Gemini adapter uses the older `google.generativeai` SDK, and a new client is created on every call.
- **Fix:** Current model defaults kept in one place; configurable `max_tokens`; read Gemini's `usage_metadata`; one client per provider instance; move to `google-genai`. **Effort:** S

### P1-16. INV-009 and the label map flag normal reports (false positives) · Reproduced
- **Where:** `config/default_policies.yaml` (INV-009); `extractor/markdown.py:30-40`
- **What happens:** `- Tax (10%): $42.05` → FAIL on INV-002/003/006/009. "A deposit of $100.00 was received." → FAIL on INV-009.
- **Fix:** Remove parenthetical text from labels and add synonyms (`total due`, `amount due`, `sales tax`, `vat`, …). Let INV-009 accept any known ground-truth figure, and add an `allow_unmatched_prose_amounts` option. **Effort:** S–M

### P1-17. Gaps in citation grounding · Reproduced
- **(a) Fixed prefix list:** the Markdown entity regex only recognizes `INV|SKU|CUST|ORD|TXN|ACC|REF` (`markdown.py:55-57`). "Per PO-9999 and EMP-42" → **PASS**; the phantom IDs are never extracted.
- **(b) Numeric IDs can't be cited:** `builder.py:410-419` only collects string ID values. A source with `"invoice_id": 1001` → citing `"1001"` → FAIL (false positive).
- **(c) Fixed ID field names:** `builder.py:333-347`. Names like `invoice_number`, `po_number`, or `skuCode` are not recognized.
- **(d) Inconsistent matching:** grounding uses an exact, case-sensitive match (`engine.py:236`), while line-item matching lowercases SKUs (`engine.py:334`).
- **(e) Citations don't check the ID's type:** any ID anywhere in the source is accepted for any citation field (a customer ID passes as `cited_invoice_id`).
- **Fix:** Make the ID field names and prefixes configurable per policy (`grounding.id_fields`, `grounding.id_patterns`), convert numeric IDs to strings, use one normalization rule, and optionally map citation fields to ID fields (`cited_invoice_id → invoice_id`). **Effort:** M

---

## P2: Performance and policy design

### P2-1. The policy YAML is read and compiled on every request
`api/app.py:210-216`. **Fix:** a startup registry (see P1-7), or a cache keyed by `(path, mtime_ns)`. **Effort:** XS

### P2-2. AST expressions are parsed again on every evaluation
`verifier/ast_eval.py:225-233`; `verifier/engine.py:67-76`. Each rule is parsed and validated up to three times per request. **Fix:** store the compiled tree and claim path on the rule, and add `evaluate_compiled`. **Effort:** S

### P2-3. Repair rebuilds the FactGraph on every attempt
`repair/graph.py:173`. **Fix:** build it once and reuse it. **Effort:** XS

### P2-4. Most policy packs never compare the AI's claims to the source · Reproduced
- `financial_variance.yaml` only checks that the claims agree with each other (`revenue - cogs == gross_profit`). Revenue claimed as 9,000,000 against a source of 1,000 → **PASS**. `rag_citations.yaml` checks self-reported counts and has no `GROUNDING_REF`. `clinical_dosage.yaml` checks dose bounds only. For example packs that people will copy, this teaches the wrong pattern.
- **Fix:** Add at least one rule per pack that compares a claim with the source (e.g. `within(claim.revenue, source.revenue, …)`), plus grounding where IDs exist. Document "compare to the source, not only internal consistency" as a rule for writing packs. **Effort:** S

### P2-5. The `numeric_tolerances` setting has no effect on AST rules · Reproduced
- `NumericTolerances` is only used by `VARIANCE_CHECK` and `LINE_ITEM_MATCH` (`engine.py:289, 310`). Every AST expression hardcodes `0.01`. `clinical_dosage.yaml` sets `0.001`, which does nothing.
- **Fix:** Expose tolerances in the evaluation context (e.g. `meta.currency_tol`, `meta.pct_tol`) and use them in the shipped policies. **Effort:** XS

---

## P3: Developer experience, docs, polish

1. **Integration tests fail instead of skipping without services** (`tests/integration/test_api_concurrency.py`). Probe the services in a fixture and skip if they're unreachable, or default to `-m "not integration"`. *XS*
2. **`CLAUDE.md` is out of date.** It says "25 tests; Phase 2 is next"; there are actually 108 tests and all phases are done. *XS*
3. **The benchmark only covers one Markdown format.** `benchmarks/generate_dataset.py` only emits `| SKU | Amount |` and `- **Tax**:`. Add a category for every Reproduced case in this report, and qualify the README's 100%/0% claims until they pass. *S*
4. **JSON `coverage_ratio` is always 1.0** (`engine.py:167-173`). Compute it properly or return `None`. *XS*
5. **Duplicate SKUs are undefined behavior** (`engine.py:316-351`). Decide whether to sum them or match one-to-one, and test it. *S*
6. **FAIL_CLOSED summary numbers are wrong** (`repair/graph.py:395-400`): `total = len(violations)`, `passed = 0`, and warnings are counted as blocking. *XS*
7. **Negative-sign discounts** (`- Discount: -$20.50`) fail INV-003/007. Pick a convention, document it, and test it. *XS*
8. **`_source_lines` metadata is mixed into claim rows** (`markdown.py:170-172`) and leaks into prompts and `repaired_output`. Keep it only in `source_spans`. *XS*
9. **Duplicate invariant IDs are accepted** (Reproduced: two rules with id `A` → `passed=1`, while the summary also reports 1 blocking failure out of 2 checked). The loader should reject duplicates. *XS*
10. **The Dockerfile ignores the version bounds in `pyproject.toml`** (`Dockerfile:30-32` installs unpinned `fastapi uvicorn redis psycopg httpx`). Use `pip install ".[api,ledger]"`, ideally with a lock file. *XS*
11. **TS SDK problems** (`packages/ts-sdk`): its version is `0.1.0` while Python is `0.3.0`; the timeout is cleared before the response body is read (`client.ts:125-136`), so a slow body can hang forever; `ErrorCode` must stay in sync by hand. Generate the types from the FastAPI OpenAPI schema. *S*
12. **API unit tests skip `lifespan`** (`tests/unit/test_redis_lock_and_ledger.py:447+` set module globals directly), which is why P0-5 went unnoticed. Add a lifespan-based fixture. *S*
13. **Deprecated calls:** `redis.close()` should be `aclose()` (`api/app.py:153`). Starlette renamed `HTTP_422_UNPROCESSABLE_ENTITY`. *XS*
14. **`request_id` isn't part of the key**, so a second caller with a new `request_id` gets the first caller's receipt, and the ledger stores only the first `request_id`. Document this, or record every requester in a `run_requests` table. *XS–S*

---

## Suggested execution plan

| Sprint | Items | Outcome |
|---|---|---|
| **1: Stop wrong verdicts and crashes** | P0-1, P0-2, P0-3, P0-4, P0-7, P3-3 | No known false negatives, crashes, or stalls; benchmark covers real formats |
| **2: The deployment works as documented** | P0-5, P0-6, P1-5, P1-6, P1-7, P1-8, P3-1, P3-2, P3-10, P3-12 | Docker image starts, signing works, packs are reachable, a fresh clone passes its tests |
| **3: Exactly-once and the ledger** | P1-1, P1-2, P1-3, P1-4, P1-9, P1-10, P1-11 | Pooled DB, correct keys and locking, tamper-evident and fully signed receipts |
| **4: Repair safety** | P0-8, P0-9, P1-12, P1-15, P3-6, P3-8 | `REPAIRED` only reflects changes to failing fields; real LLMs work; no PII leaks |
| **5: Production operations** | P1-13, P1-14, P1-16, P1-17, P2-1 … P2-5 | Logs, auth, better grounding and packs, lower latency |
| **6: Polish** | remaining P3 | Clear semantics and aligned SDKs |

After each sprint: run `python -m pytest -v`, then `python benchmarks/run_eval.py --verify-thresholds`, update `docs/04_ROADMAP.md`, and add a `CHANGELOG.md` entry.

---

## Reproduction scripts

Run from the repo root (`pip install -e ".[dev,api,ledger]"`).

### A. Markdown verdicts (P0-1, P0-7, P1-16, P3-7)

```python
from proofgate import verify, load_policy, VerifyRequest, AIOutputInput

pol = load_policy("config/default_policies.yaml")
src = {"invoice_id": "INV-1", "currency": "USD",
       "line_items": [{"sku": "SKU-101", "qty": 2, "unit_price": "150.00", "amount": "300.00"},
                      {"sku": "SKU-205", "qty": 1, "unit_price": "120.50", "amount": "120.50"}],
       "tax_rate": "0.10", "discount_amount": "20.50"}
base = "Invoice [ID:INV-1] for `SKU-101` and `SKU-205`.\n\n"
ok = "- Subtotal: $420.50\n- Tax: $42.05\n- Discount: $20.50\n- Grand total: $442.05\n"
table = ("| SKU | Qty | Unit Price | Line Total |\n|---|---|---|---|\n"
         "| SKU-101 | 2 | 150.00 | 300.00 |\n| SKU-205 | 1 | 120.50 | 120.50 |\n\n")
cases = {                                                     # observed  (expected)
    "baseline correct":                 base + ok,             # PASS      (PASS)
    "table, Unit Price column":         base + table + ok,     # FAIL      (PASS)
    "table with $ cells":               base + table.replace("| 3", "| $3").replace("| 1", "| $1") + ok,  # FAIL (PASS)
    "Tax (10%) label":                  base + ok.replace("- Tax:", "- Tax (10%):"),                     # FAIL (PASS)
    "discount written -$20.50":         base + ok.replace("$20.50", "-$20.50"),                          # FAIL (decide)
    "WRONG grand total, then correct":  base + "- Grand total: $999.00\n" + ok,                          # PASS (FAIL!)
    "prose deposit amount":             base + ok + "\nA deposit of $100.00 was received.\n",            # FAIL (PASS)
    "unlisted phantom prefix":          "Per PO-9999 and EMP-42:\n" + ok,                                # PASS (FAIL!)
}
for name, md in cases.items():
    r = verify(VerifyRequest(request_id="r", policy_id="p", source_data=src,
                             ai_output=AIOutputInput(format="markdown", payload=md)), pol)
    print(f"{name:34s} -> {r.status.value} {[v.invariant_id for v in r.violations]}")
```

### B. Crash, DoS, fail-open (P0-2, P0-3, P0-4, P2-4)

```python
import time
from proofgate import verify, load_policy, load_policy_from_dict, VerifyRequest, AIOutputInput
from proofgate.extractor.markdown import MarkdownClaimExtractor as M

def run(payload, policy, fmt="markdown", source=None):
    return verify(VerifyRequest(request_id="r", policy_id="p", source_data=source or {},
                                ai_output=AIOutputInput(format=fmt, payload=payload)), policy)

pol = load_policy("config/default_policies.yaml")

# P0-3: uncaught decimal.Overflow
try:
    run("- Subtotal: 9.9E+999999\n- Tax: 9.9E+999999\n- Discount: 0\n- Grand total: 1\n", pol)
except Exception as e:
    print("P0-3 uncaught:", type(e).__name__)

# P0-2: quadratic regex (2.4-5.9 s at n=20000 on the review machine)
line = "Note: a" + " " * 20000 + "b"
t = time.perf_counter(); M._KV_LINE.match(line); print(f"P0-2 regex: {time.perf_counter()-t:.2f}s")

# P0-4a: SCHEMA_INVARIANT silently ignored -> PASS, 0 rules checked
p = load_policy_from_dict({"policy_name": "x", "invariants": [
    {"id": "S1", "name": "s", "check_type": "SCHEMA_INVARIANT", "expr": "claim.a == 1"}]})
r = run({"a": 999}, p, fmt="json"); print("P0-4a:", r.status.value, r.summary.total_rules_checked)

# P0-4b: when_present hides invalid values -> PASS
p = load_policy("config/packs/sql_analytics.yaml")
r = run({"row_count": 10, "total_revenue": "a lot"}, p, fmt="json",
        source={"row_count": 10, "total_revenue": "5000.00"})
print("P0-4b:", r.status.value)

# P2-4: financial pack never compares to source -> PASS
p = load_policy("config/packs/financial_variance.yaml")
r = run({"revenue": 9_000_000, "cogs": 1, "gross_profit": 8_999_999,
         "operating_expenses": 0, "operating_income": 8_999_999}, p, fmt="json",
        source={"revenue": 1000, "cogs": 400})
print("P2-4:", r.status.value)
```

### C. Wiring (P0-5, P0-6, P1-6, P1-12)

```python
import sys, ast, inspect, proofgate.api.app
m = sys.modules["proofgate.api.app"]
g = [n for n in ast.walk(ast.parse(inspect.getsource(m.lifespan))) if isinstance(n, ast.Global)][0]
print("P0-5 signing key declared global:", "signing_private_key_pem" in g.names)   # False

from proofgate.verifier.policy import load_policy
try:
    load_policy("config/nope.yaml")
except Exception as e:
    print("P1-6 missing policy raises:", type(e).__name__)                       # PolicySyntaxError

from proofgate.ledger.postgres import _redact_violation
print("P1-12:", _redact_violation({"claim_path": "$.cited_email", "claimed_value": "jane@example.com",
                                    "message": "Phantom citation 'jane@example.com'"})["message"])
```

```bash
# P0-6: non-editable install has no migrations and resolves a non-existent path
pip install --no-deps --target /tmp/pg-wheel .
python -I -c "import sys,pathlib; sys.path.insert(0,'/tmp/pg-wheel'); import importlib.util as u; \
o=pathlib.Path(u.find_spec('proofgate').origin).parent; \
print((o/'api'/'app.py').resolve().parents[3]/'migrations'/'001_init_ledger.sql', any(o.rglob('*.sql')))"
```
