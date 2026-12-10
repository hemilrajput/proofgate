# Phase 3 Playbook — Markdown Claim Extractor & Model-Agnostic Surgical Repair

**Goal:** Enable ProofGate to verify semi-structured Markdown audit reports (not just JSON) and automatically heal only failed claim nodes via a bounded LangGraph workflow that works with **any LLM provider**.

**Prerequisites:** Phase 2 complete. Reference [02_ARCHITECTURE.md](../02_ARCHITECTURE.md) and [03_SPECIFICATION.md](../03_SPECIFICATION.md).

---

## 1. Exact Target Files to Create / Update

```text
proofgate/
├── src/proofgate/
│   ├── extractor/
│   │   ├── __init__.py
│   │   └── markdown.py            # Deterministic parser for Markdown tables, KV metrics & [ID:...] tags
│   └── repair/
│       ├── __init__.py
│       ├── provider.py            # Model-agnostic LLMProvider Protocol + Anthropic/OpenAI/Gemini/Ollama adapters
│       └── graph.py               # Bounded LangGraph SurgicalRepairGraph + token telemetry
├── src/proofgate/verifier/engine.py # Wire Markdown extractor when ai_output.format == "markdown"
└── tests/unit/
    ├── test_markdown_extractor.py # Table parsing, currency stripping, citation extraction tests
    └── test_surgical_repair.py    # Mocked LLMProvider: pass on 1st patch, fail-closed on max_attempts
```

---

## 2. Detailed Component Contracts

### 2.1 Markdown Claim Extractor (`src/proofgate/extractor/markdown.py`)
Must extract structured fields **deterministically without calling an LLM**:
- **Key-Value Metrics:** Parse patterns like `- Subtotal: $420.50`, `**Grand Total:** USD 442.05`, `Tax Amount: 42.05` -> normalize keys (`subtotal`, `grand_total`, `tax_amount`) and strip currency symbols/commas (`$1,240.50` -> `Decimal("1240.50")`).
- **Markdown Tables:** Parse `| SKU | Qty | Amount |` tables into structured `items` list preserving row provenance.
- **Inline Citations:** Extract `[ID:INV-2026-0042]`, `INV-2026-0042`, or backticked SKU references into `cited_entities: list[str]` for `GROUNDING_REF` checks.
- **Percentages:** Parse `+15.2%` / `-12.4%` variance metrics into `reported_variance_pct`.
- **Span Provenance:** Return both extracted `claims: dict[str, Any]` and `source_spans: dict[str, tuple[int, int]]` (line/section index) so surgical repair knows *exactly* which lines to patch without touching valid prose.

### 2.2 Model-Agnostic `LLMProvider` Protocol (`src/proofgate/repair/provider.py`)
**Mandatory Multi-Model Rule:** ProofGate must never lock users to one LLM vendor. Define a minimal async protocol:

```python
@dataclass(frozen=True, slots=True)
class RepairLLMResult:
    patched_payload: dict[str, Any] | str
    prompt_tokens: int
    completion_tokens: int
    model_name: str

class LLMProvider(Protocol):
    async def repair_nodes(
        self,
        *,
        broken_nodes: list[RuleViolation],
        ground_truth_slice: dict[str, Any],
        current_payload: dict[str, Any] | str,
        output_format: Literal["json", "markdown"],
    ) -> RepairLLMResult: ...
```

Provide clean, optional-dependency adapters (lazy-imported so unused vendor SDKs are never required):
- `OpenAICompatibleProvider` (works for OpenAI GPT, Azure, vLLM, Groq, and local **Ollama** via `base_url`)
- `AnthropicProvider` (Claude models)
- `GeminiProvider` (Google Gemini models)
- `FakeRepairProvider` (deterministic test adapter for offline tests)

### 2.3 Bounded LangGraph Surgical Repair (`src/proofgate/repair/graph.py`)
Implement the state machine defined in `docs/02_ARCHITECTURE.md`:
1. **`verify_node`:** Run `VerifierEngine.verify(...)`. If `PASS`, emit `status = PASS` (or `REPAIRED` if `attempts > 0`).
2. **`extract_failed_nodes`:** Collect only failing `ClaimNode`s + minimal matching ground-truth slice from `FactGraph` (never send irrelevant raw records!).
3. **`budget_guard`:** If `attempts >= repair.max_attempts`, transition directly to **`fail_closed_node`** -> return `status = VerificationStatus.FAIL_CLOSED` with `PG_REPAIR_EXHAUSTED` violation.
4. **`surgical_patch_node`:** Call `LLMProvider.repair_nodes(...)`, merge **only** the patched fields/lines back into the original payload (preserving all passing sections byte-for-byte), increment `attempts`, track `repair_tokens_used` vs estimated full-regeneration baseline, and loop back to `verify_node`.

---

## 3. Security & Reliability Guardrails

- **Prompt Injection Defense in Repair:** Wrap `current_payload` inside explicit XML/JSON boundary tags and strictly instruct the repair call to return structured JSON node patches only; re-verification (`VerifierEngine`) remains the sole authority—no LLM self-certification!
- **Partial-Merge Guarantee:** If a repair attempt edits a field that was previously passing and breaks another invariant, the next `verify_node` pass catches it immediately before delivery.
- **API Integration:** In `src/proofgate/api/app.py`, when `request.repair.enabled` is `True` and `status == FAIL`, invoke `SurgicalRepairGraph` inside the existing Redis lock before committing the final `REPAIRED` or `FAIL_CLOSED` receipt to PostgreSQL (`claim_violations.repaired = TRUE`).

---

## 4. Required Tests & Acceptance Criteria

1. `tests/unit/test_markdown_extractor.py`:
   - Extracts totals, negative currency values, comma-formatted numbers, tables, and inline citations deterministically.
   - Confirms `VerifierEngine.verify()` handles `format="markdown"` cleanly.
2. `tests/unit/test_surgical_repair.py`:
   - Uses `FakeRepairProvider`: initial `grand_total` mismatch repairs in 1 attempt -> `status == REPAIRED`, passing sections preserved untouched.
   - Provider returning persistently bad math hits `max_attempts=2` -> strictly returns `status == FAIL_CLOSED` (never `PASS`).
   - Provider swapping a valid field into a phantom citation is caught on re-verification.

### Verification Command
```bash
python -m pytest tests/unit -v
```
