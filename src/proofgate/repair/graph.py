"""Bounded surgical repair state graph (LangGraph-compatible with zero-extra fallback)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, TypedDict

from proofgate.extractor.markdown import MarkdownClaimExtractor
from proofgate.graph.builder import FactGraph, FactGraphBuilder, canonical_json, sha256_hex
from proofgate.models import (
    AIOutputInput,
    ErrorCode,
    RuleViolation,
    Severity,
    VerificationPolicy,
    VerificationStatus,
    VerificationSummary,
    VerifyRequest,
    VerifyResponse,
)
from proofgate.repair.provider import LLMProvider
from proofgate.verifier.engine import VerifierEngine

try:
    from langgraph.graph import END, StateGraph

    LANGGRAPH_AVAILABLE = True
except ImportError:
    END = "__end__"
    StateGraph = None
    LANGGRAPH_AVAILABLE = False


@dataclass(frozen=True, slots=True)
class RepairResult:
    """Outcome of a bounded surgical repair run including token telemetry."""

    response: VerifyResponse
    final_payload: dict[str, Any] | str
    attempts: int
    initial_violations: list[RuleViolation]
    repair_tokens_used: int
    estimated_baseline_tokens: int
    token_savings_pct: float


class _RepairState(TypedDict, total=False):
    request: VerifyRequest
    policy: VerificationPolicy
    fact_graph: FactGraph
    working_payload: dict[str, Any] | str
    attempts: int
    repair_tokens_used: int
    initial_violations: list[RuleViolation]
    latest_response: VerifyResponse
    done: bool


def _build_ground_truth_slice(fact_graph: FactGraph, violations: list[RuleViolation]) -> dict[str, Any]:
    """Extract only ground-truth fields relevant to failing violations."""
    error_codes = {v.error_code for v in violations}
    src = fact_graph.normalized_source
    gt_slice: dict[str, Any] = {}

    if ErrorCode.PHANTOM_CITATION in error_codes:
        gt_slice["valid_entity_ids"] = sorted(fact_graph.entity_ids)

    if ErrorCode.VARIANCE_DRIFT in error_codes:
        for key in ("baseline_amount", "current_amount"):
            if key in src:
                gt_slice[key] = str(src[key])

    if error_codes & {ErrorCode.INVARIANT_MISMATCH, ErrorCode.MISSING_CLAIM_FIELD}:
        if fact_graph.line_items:
            gt_slice["line_items"] = [
                {k: str(v) for k, v in item.items()} for item in fact_graph.line_items
            ]
        for key in ("tax_rate", "tax_amount", "discount_amount", "subtotal", "grand_total", "currency"):
            if key in src:
                gt_slice[key] = str(src[key])

    return gt_slice


def _merge_patch(
    original_payload: dict[str, Any] | str,
    patch: dict[str, Any] | str,
    output_format: str,
) -> dict[str, Any] | str:
    """Apply patch strictly to targeted keys or markdown lines while preserving passing sections."""
    if output_format == "json":
        if not isinstance(original_payload, dict) or not isinstance(patch, dict):
            raise ValueError("JSON surgical repair requires dict payload and dict patch")
        return {**original_payload, **patch}

    # Markdown surgical merge
    if isinstance(patch, str):
        return patch

    if not isinstance(original_payload, str) or not isinstance(patch, dict):
        raise ValueError("Markdown surgical repair requires str payload and dict/str patch")

    extracted = MarkdownClaimExtractor.extract(original_payload)
    lines = list(extracted.lines)

    for key, replacement in patch.items():
        if key.isdigit():
            line_idx = int(key)
            if 0 <= line_idx < len(lines):
                lines[line_idx] = str(replacement)
            continue

        span = extracted.source_spans.get(key)
        if span is None:
            continue
        start_idx, end_idx = span
        if start_idx == end_idx and 0 <= start_idx < len(lines):
            rep_str = str(replacement)
            if ":" in rep_str or rep_str.lstrip().startswith(("-", "*", "|")):
                lines[start_idx] = rep_str
            else:
                # Preserve existing Markdown label/formatting and swap only the metric value.
                prefix, _sep, _old = lines[start_idx].partition(":")
                lines[start_idx] = f"{prefix}: {rep_str}"

    return "\n".join(lines)


def _resign_response(
    base: VerifyResponse,
    *,
    status: VerificationStatus,
    violations: list[RuleViolation],
    extra_blocking: int = 0,
) -> VerifyResponse:
    blocking = sum(1 for v in violations if v.severity == Severity.BLOCKING) + extra_blocking
    warnings = sum(1 for v in violations if v.severity == Severity.WARNING)
    receipt_payload = canonical_json([v.model_dump(mode="json") for v in violations])
    receipt_signature = sha256_hex(
        f"{base.idempotency_key}:{status.value}:{receipt_payload}:{base.verified_at.isoformat()}"
    )
    return base.model_copy(
        update={
            "status": status,
            "violations": violations,
            "receipt_signature": receipt_signature,
            "summary": VerificationSummary(
                total_rules_checked=base.summary.total_rules_checked,
                passed=base.summary.passed,
                warnings=warnings,
                blocking_failures=blocking,
            ),
        }
    )


def _estimate_baseline_tokens(request: VerifyRequest) -> int:
    source_chars = len(canonical_json(request.source_data))
    output_chars = len(
        canonical_json(request.ai_output.payload)
        if isinstance(request.ai_output.payload, dict)
        else str(request.ai_output.payload)
    )
    # Full regeneration resends entire source + full output prompt + full output completion.
    return max(100, (source_chars + output_chars * 2) // 4)


class SurgicalRepairGraph:
    """Bounded LangGraph-style verify -> extract_failed -> patch -> re-verify state machine."""

    def __init__(self, provider: LLMProvider) -> None:
        self._provider = provider

    def _verify_node(self, state: _RepairState) -> _RepairState:
        req = state["request"]
        working_req = req.model_copy(
            update={
                "ai_output": AIOutputInput(
                    format=req.ai_output.format,
                    payload=state["working_payload"],
                )
            }
        )
        resp = VerifierEngine.verify(working_req, state["policy"])
        initial_violations = state.get("initial_violations")
        if initial_violations is None and resp.summary.blocking_failures > 0:
            initial_violations = list(resp.violations)

        if resp.summary.blocking_failures == 0:
            final_status = (
                VerificationStatus.REPAIRED
                if state["attempts"] > 0
                else VerificationStatus.PASS
            )
            final_resp = _resign_response(
                resp,
                status=final_status,
                violations=list(resp.violations),
            )
            return {
                **state,
                "initial_violations": initial_violations or [],
                "latest_response": final_resp,
                "done": True,
            }

        return {
            **state,
            "initial_violations": initial_violations or [],
            "latest_response": resp,
            "done": False,
        }

    def _fail_closed_node(self, state: _RepairState) -> _RepairState:
        latest = state["latest_response"]
        exhausted = RuleViolation(
            invariant_id="REPAIR_BUDGET",
            severity=Severity.BLOCKING,
            error_code=ErrorCode.REPAIR_EXHAUSTED,
            claim_path="$",
            message=f"Surgical repair exhausted after {state['attempts']} attempt(s)",
        )
        violations = [*latest.violations, exhausted]
        final_resp = _resign_response(
            latest,
            status=VerificationStatus.FAIL_CLOSED,
            violations=violations,
        )
        return {**state, "latest_response": final_resp, "done": True}

    async def _surgical_patch_node(self, state: _RepairState) -> _RepairState:
        latest = state["latest_response"]
        blocking_violations = [v for v in latest.violations if v.severity == Severity.BLOCKING]
        gt_slice = _build_ground_truth_slice(state["fact_graph"], blocking_violations)
        fmt = state["request"].ai_output.format

        llm_result = await self._provider.repair_nodes(
            broken_nodes=blocking_violations,
            ground_truth_slice=gt_slice,
            current_payload=state["working_payload"],
            output_format=fmt,
        )
        merged = _merge_patch(state["working_payload"], llm_result.patched_payload, fmt)
        tokens_added = llm_result.prompt_tokens + llm_result.completion_tokens

        return {
            **state,
            "working_payload": merged,
            "attempts": state["attempts"] + 1,
            "repair_tokens_used": state["repair_tokens_used"] + tokens_added,
        }

    async def run(self, request: VerifyRequest, policy: VerificationPolicy) -> RepairResult:
        """Execute bounded surgical repair until PASS/REPAIRED or FAIL_CLOSED."""
        fact_graph = FactGraphBuilder.build(request.source_data)
        state: _RepairState = {
            "request": request,
            "policy": policy,
            "fact_graph": fact_graph,
            "working_payload": (
                dict(request.ai_output.payload)
                if isinstance(request.ai_output.payload, dict)
                else request.ai_output.payload
            ),
            "attempts": 0,
            "repair_tokens_used": 0,
            "done": False,
        }

        if LANGGRAPH_AVAILABLE and StateGraph is not None:
            state = await self._run_with_langgraph(state)
        else:
            state = await self._run_builtin_loop(state)

        baseline_tokens = _estimate_baseline_tokens(request)
        used = state["repair_tokens_used"]
        savings = (
            round(max(0.0, (1.0 - (used / baseline_tokens)) * 100.0), 2)
            if used > 0
            else 0.0
        )

        return RepairResult(
            response=state["latest_response"],
            final_payload=state["working_payload"],
            attempts=state["attempts"],
            initial_violations=state.get("initial_violations", []),
            repair_tokens_used=used,
            estimated_baseline_tokens=baseline_tokens,
            token_savings_pct=savings,
        )

    async def _run_builtin_loop(self, state: _RepairState) -> _RepairState:
        max_attempts = state["request"].repair.max_attempts
        while True:
            state = self._verify_node(state)
            if state["done"]:
                return state
            if state["attempts"] >= max_attempts:
                return self._fail_closed_node(state)
            state = await self._surgical_patch_node(state)

    async def _run_with_langgraph(self, initial_state: _RepairState) -> _RepairState:
        assert StateGraph is not None
        graph = StateGraph(_RepairState)
        graph.add_node("verify", self._verify_node)
        graph.add_node("patch", self._surgical_patch_node)
        graph.add_node("fail_closed", self._fail_closed_node)

        def _route(state: _RepairState) -> str:
            if state["done"]:
                return "end"
            if state["attempts"] >= state["request"].repair.max_attempts:
                return "fail_closed"
            return "patch"

        graph.set_entry_point("verify")
        graph.add_conditional_edges(
            "verify",
            _route,
            {"end": END, "patch": "patch", "fail_closed": "fail_closed"},
        )
        graph.add_edge("patch", "verify")
        graph.add_edge("fail_closed", END)

        compiled = graph.compile()
        return await compiled.ainvoke(initial_state)
