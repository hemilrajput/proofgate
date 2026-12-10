# 01 — Problem Statement & Vision

## 1. The Core Industry Problem

Modern AI applications rely on LLMs (Claude, GPT, Gemini, open-weights) to synthesize database records, invoices, inventory logs, and financial summaries into human-readable audit reports or structured API payloads.

Despite major improvements in reasoning models, **LLMs remain probabilistic token predictors**, not arithmetic or transactional engines. In real-world production systems, this creates four recurring failures:

1. **Silent Arithmetic & Aggregation Drift:** An LLM correctly lists 12 invoice line items, then prints a subtotal or tax calculation that is off by 4.2% or fabricated entirely.
2. **Phantom Citations & Stale Entity IDs:** Narrative summaries reference order IDs (`ORD-9941`), customer tiers, or timestamps that do not exist in the underlying database snapshot.
3. **Expensive "Retry-Everything" Loops:** When a single paragraph in a 10-section report fails validation, teams blindly re-run the entire prompt—burning tokens, adding latency, and often breaking previously correct sections.
4. **Zero Cryptographic Auditability:** Compliance, finance, and enterprise teams cannot answer a simple audit question: *"Which exact database snapshot and rule checks proved this AI report accurate at generation time?"*

### Why Existing Solutions Fall Short

| Existing Pattern | Mechanism | Critical Gap |
|---|---|---|
| **Prompt Engineering** | "Double-check your math and do not hallucinate" | Purely advisory; still fails stochastically at scale |
| **Schema Validation (Pydantic/Zod)** | Checks JSON field types (`float`, `str`) | Validates *shape*, not *truth* (`"grand_total": 999.0` passes type checks even when actual sum is `450.0`) |
| **LLM-as-a-Judge** | Uses another LLM to grade faithfulness | Slow, costly, non-deterministic, and prone to shared blind spots on math & constraints |

---

## 2. The ProofGate Thesis

> **Generation can be probabilistic; verification must be deterministic.**

ProofGate separates **synthesis** (what LLMs are great at) from **verification** (what ASTs, graph lookups, and transactional databases are built for).

Instead of asking a second AI whether the first AI lied, ProofGate:
1. Builds a deterministic **Ground-Truth Fact Graph** directly from the raw source records *before or alongside* generation.
2. Extracts atomic, typed **Claims** (numeric totals, entity citations, percentages, state transitions) from the AI output.
3. Evaluates declarative invariants using a **Zero-LLM Safe AST Expression Engine** and exact entity-set matching.
4. Emits an immutable, SHA-256 **Audit Proof Receipt** stored in PostgreSQL with **Redis atomic idempotency locks** (preventing duplicate concurrent checks or stale cache reads).
5. On failure, passes **only the failed claim nodes + exact error diffs** to a **LangGraph Surgical Repair** step—never re-running valid sections.

---

## 3. Target Use Cases

- **Automated Financial & Invoice Audits:** Verifying AI-generated monthly spend summaries, tax breakdowns, and discount reconciliations.
- **Supply-Chain & Inventory Reports:** Checking stock-level warnings, SKU counts, and warehouse variance claims against live DB snapshots.
- **Compliance & Risk Summaries:** Guaranteeing zero fabricated citations or policy violations before customer-facing delivery.
- **Agentic Tool-Call Pre-Flight Gate:** Validating LLM-proposed state mutations (refund amounts, order totals) before executing downstream writes.

---

## 4. Non-Goals (Scope Discipline)

To keep ProofGate fast, sharp, and production-grade, v1.x explicitly **will not**:
- Act as an LLM router, prompt marketplace, or generic RAG vector store.
- Perform subjective tone/style grading ("is this paragraph polite enough?").
- Depend on running an LLM inside the core verification path (the core verifier runs completely offline/zero-API).

---

## 5. Open-Source Differentiation

Most GitHub AI projects today wrap an SDK around OpenAI/Anthropic and call it an "AI Agent". ProofGate targets the **Reliability & Verification Layer**:
- **Zero-LLM Core:** Core verifier has zero LLM dependencies and runs in single-digit milliseconds.
- **Safe AST Rule DSL:** Borrows compiler/static-analysis rigor rather than dangerous Python `eval()`.
- **Concurrency-Safe Ledger:** Brings distributed backend engineering (Redis mutex locks, idempotency keys, transactional Postgres logs) into AI pipelines.
- **Polyglot Friendly:** Python verification engine + FastAPI server first, followed by a strict TypeScript SDK (`@proofgate/sdk`) for Node/Next.js stacks.
