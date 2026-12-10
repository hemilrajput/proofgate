# 02 — System Architecture

## 1. High-Level Architecture

ProofGate is designed as a modular 4-engine pipeline. Each engine has a single responsibility, strict typed boundaries (Pydantic v2 models), and clear failure isolation.

```mermaid
flowchart TD
    subgraph Inputs
        RAW["Source Snapshot (JSON / DB Rows)"]
        AI["LLM Output (Markdown / JSON)"]
        POL["Policy YAML (Invariants)"]
    end

    subgraph E1["Engine 1: Ground-Truth Fact Graph"]
        FG["FactGraphBuilder\n- Normalizes entities & numeric totals\n- Computes SHA-256 source_hash"]
    end

    subgraph E2["Engine 2: Claim Extractor & AST Verifier"]
        CE["ClaimExtractor\n- Parses JSON blocks & Markdown tables/citations\n- Maps claims to ClaimNode objects"]
        AST["SafeASTEvaluator\n- Zero-eval Python ast.NodeVisitor\n- Evaluates policy invariants + tolerances"]
        GR["GroundingVerifier\n- Set membership & delta variance checks"]
    end

    subgraph E3["Engine 3: Atomic Audit Ledger"]
        RD["Redis Mutex & Cache\n- SET NX EX idempotency lock\n- Stores fast verification cache"]
        PG["PostgreSQL Ledger\n- Immutable audit_runs & claim_failures\n- Generates SHA-256 Proof Receipt"]
    end

    subgraph E4["Engine 4: Surgical Repair (LangGraph)"]
        LG["SurgicalRepairGraph\n- Isolates failed ClaimNodes only\n- Prompts repair with exact diff\n- Bounded retries -> Re-verify -> Fail-Closed"]
    end

    RAW --> FG
    AI --> CE
    POL --> AST
    FG --> AST
    FG --> GR
    CE --> AST
    CE --> GR
    AST --> RD
    GR --> RD
    RD --> PG
    AST -->|On Failure| LG
    GR -->|On Failure| LG
    LG -->|Patched Output| CE
```

---

## 2. Core Components

### Engine 1: Ground-Truth Fact Graph (`src/proofgate/graph/`)
Converts raw domain payloads (invoices, inventory rows, transactions) into an immutable, queryable `FactGraph`.
- **Canonical Serialization:** Keys sorted deterministically before computing `source_hash` (SHA-256) so identical inputs yield identical hashes across machines.
- **Precomputed Aggregates:** Derives exact `Decimal` sums, counts, min/max values, and entity ID indexes (`entity_index: dict[str, dict]`) without floating-point drift.
- **No Trust in Prompt Echoes:** Even if the LLM returns input metadata inside its output, ProofGate always reads ground truth exclusively from `FactGraph`.

### Engine 2: Claim Extractor & Zero-LLM Verifier (`src/proofgate/extractor/`, `src/proofgate/verifier/`)
- **Two Extraction Modes:**
  1. **Structured JSON Mode (Primary):** Extracts typed claims directly from JSON paths (`$.summary.grand_total`, `$.items[*].amount`).
  2. **Semi-Structured Markdown Mode (Phase 2):** Uses regex + Markdown table/inline-entity parsers to extract figures (`$1,240.50`, `14.5%`) and citation tags (`[ID:INV-104]`) from narrative reports.
- **Safe AST Rule Evaluator:** Parses YAML policy expressions (e.g., `abs(sum(line_items.amount) - claim.subtotal) <= 0.01`) via Python's `ast.parse(..., mode="eval")` and walks the syntax tree with a strict allowlist of operators and helper functions. Never invokes `eval()` or `exec()`.
- **Grounding & Variance Checks:**
  - `GROUNDING_REF`: Verifies every cited ID exists in `FactGraph.entity_index`.
  - `VARIANCE_CHECK`: Verifies calculated percentage changes `(new - old) / old * 100` within configured tolerance.

### Engine 3: Atomic Audit Ledger (`src/proofgate/ledger/`)
Applies transactional backend discipline to AI verification:
- **Idempotency Key:** Derived as `SHA-256(source_hash + output_hash + policy_hash)`.
- **Redis Atomic Lock (`SET lock:verify:{idempotency_key} {worker_id} NX PX 15000`):** Prevents duplicate parallel API requests or webhook retries from running duplicate repairs or creating duplicate ledger entries. Uses Lua-script compare-and-delete on release.
- **PostgreSQL Audit Trail:** Persists every run (`PASS`, `FAIL`, `REPAIRED`, `FAIL_CLOSED`) with exact violated invariant IDs, latency metrics, and a verifiable **Proof Receipt**.

### Engine 4: LangGraph Surgical Repair (`src/proofgate/repair/`)
When verification fails and `repair.mode == "SURGICAL_NODE"`, ProofGate invokes a bounded LangGraph state machine:

```mermaid
stateDiagram-v2
    [*] --> VerifyOutput
    VerifyOutput --> EmitProofReceipt : All BLOCKING rules pass
    VerifyOutput --> ExtractFailedNodes : Any BLOCKING rule fails
    ExtractFailedNodes --> CheckBudget
    CheckBudget --> FailClosed : attempts >= max_attempts
    CheckBudget --> SurgicalPatchLLM : attempts < max_attempts
    SurgicalPatchLLM --> MergePatch : Returns fixed node/section only
    MergePatch --> VerifyOutput : Re-run deterministic verifier
    EmitProofReceipt --> [*]
    FailClosed --> [*]
```

- **Minimal Context Surgical Prompt:** Only sends the specific broken claim, its expected ground-truth value from `FactGraph`, and the exact invariant failure message—never regenerating already-verified sections.
- **Fail-Closed Guarantee:** If the bounded retry budget (`max_attempts: 2`) exhausts without passing all `BLOCKING` rules, ProofGate halts delivery and returns an explicit `FAIL_CLOSED` receipt instead of leaking unverified AI text.

---

## 3. Execution Modes

| Mode | Dependencies | Latency Target | Intended Usage |
|---|---|---|---|
| **Embedded Library (`verify()`)** | Python core only (no DB/Redis required) | `< 10 ms` | Unit tests, inline Python workers, CI gates |
| **API + Ledger Service** | FastAPI + Redis + PostgreSQL | `< 35 ms` (cached/pass) | Microservice gate for multi-service stacks (Laravel, Node, Python) |
| **Verify + Surgical Repair** | Core + LangGraph + LLM provider | `500–2500 ms` (only on fail) | Production pipelines needing self-healing reports |

---

## 4. Architectural Invariants

1. **Pure Core Verifier:** `FactGraph` and `VerifierEngine` must remain pure functions with zero network or DB side effects so they can be property-tested cleanly.
2. **Exact Arithmetic:** Financial values inside `FactGraph` and evaluator calculations use `decimal.Decimal` (or quantized floats only at tolerance comparison), avoiding `0.1 + 0.2 != 0.3` surprises.
3. **Strict Fail-Closed Default:** Unknown operators, malformed AST policies, missing ground-truth fields, or exhausted repair attempts must raise explicit errors or emit `FAIL_CLOSED`, never silent passes.
