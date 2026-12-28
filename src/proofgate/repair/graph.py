"""Bounded LangGraph-style surgical repair state machine.

Implements the verify -> extract -> budget-guard -> patch -> re-verify loop.
The graph runs offline without the LangGraph package (each node is a plain method); it maps 1:1 to LangGraph nodes so it can be wrapped in a real ``StateGraph`` later. VerifierEngine remains the sole authority — the LLM never self-certifies.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from proofgate.errors import VerificationEvaluationError
from proofgate.graph.builder import FactGraphBuilder, canonical_json, sha256_hex
from proofgate.models import (
    AIOutputInput,
    ErrorCode,
    RepairAttemptRecord,
    RepairLineage,
    RuleViolation,
    Severity,
    VerificationPolicy,
    VerificationStatus,
    VerificationSummary,
    VerifyRequest,
    VerifyResponse,
)
from proofgate.repair.patching import (
    PatchRejectedError,
    apply_json_patch,
    apply_markdown_patch,
    editable_markdown_lines,
    out_of_scope_paths,
    repair_scope,
)
from proofgate.repair.provider import LLMProvider, RepairLLMResult
from proofgate.verifier.engine import VerifierEngine


@dataclass(slots=True)
class _RepairState:
    """Mutable repair graph state (one verification run)."""

    request: VerifyRequest
    policy: VerificationPolicy
    provider: LLMProvider
    max_attempts: int
    max_tokens: int | None
    failure_mode: str
    attempts: int = 0
    repair_tokens_used: int = 0
    original_output_hash: str = ""
    best_payload: Any = field(init=False)
    best_response: VerifyResponse | None = None
    status: VerificationStatus = VerificationStatus.FAIL
    violations: list[RuleViolation] = field(default_factory=list)
    initial_violations: list[RuleViolation] = field(default_factory=list)
    attempt_records: list[RepairAttemptRecord] = field(default_factory=list)
    aborted_reason: str | None = None

    def __post_init__(self) -> None:
        self.best_payload = self.request.ai_output
        self.original_output_hash = sha256_hex(canonical_json(self.request.ai_output.payload))


class SurgicalRepairGraph:
    """Bounded surgical repair orchestrator.

    Only failed claim nodes are sent to the LLM; passing sections are
    preserved byte-for-byte. Exhausting ``max_attempts`` returns
    ``FAIL_CLOSED`` with ``PG_REPAIR_EXHAUSTED``.
    """

    def __init__(
        self,
        request: VerifyRequest,
        policy: VerificationPolicy,
        provider: LLMProvider,
    ) -> None:
        self._state = _RepairState(
            request=request,
            policy=policy,
            provider=provider,
            max_attempts=request.repair.max_attempts,
            max_tokens=request.repair.max_tokens,
            failure_mode=request.repair.failure_mode,
        )

    @property
    def attempts(self) -> int:
        return self._state.attempts

    @property
    def initial_violations(self) -> list[RuleViolation]:
        return list(self._state.initial_violations)

    # ------------------------------------------------------------------ #
    # Entry point
    # ------------------------------------------------------------------ #

    async def run(self) -> VerifyResponse:
        """Execute the bounded repair loop and return a final receipt."""
        # Verification is CPU-bound; keep it off the event loop.
        initial_resp = await asyncio.to_thread(self._verify_payload, self._state.best_payload)
        self._state.best_response = initial_resp
        self._state.violations = list(initial_resp.violations)

        if initial_resp.status == VerificationStatus.PASS:
            self._state.status = VerificationStatus.PASS
            return initial_resp

        self._state.initial_violations = list(initial_resp.violations)
        self._state.status = VerificationStatus.FAIL

        while self._state.status not in (
            VerificationStatus.PASS,
            VerificationStatus.REPAIRED,
            VerificationStatus.FAIL_CLOSED,
        ):
            if self._state.attempts >= self._state.max_attempts:
                self._state.aborted_reason = f"max_attempts ({self._state.max_attempts}) exhausted"
                return self._handle_exhausted(self._state.violations)

            if (
                self._state.max_tokens is not None
                and self._state.repair_tokens_used >= self._state.max_tokens
            ):
                self._state.aborted_reason = (
                    f"max_tokens ({self._state.max_tokens}) budget exhausted"
                )
                return self._handle_exhausted(self._state.violations)

            broken_nodes, ground_truth_slice = self._extract_failed_nodes()
            await self._surgical_patch_step(broken_nodes, ground_truth_slice)

        return self._state.best_response or self._build_fail_response()

    # ------------------------------------------------------------------ #
    # Nodes
    # ------------------------------------------------------------------ #

    def _verify_payload(self, payload: Any) -> VerifyResponse:
        """Run stateless VerifierEngine.verify on a candidate payload."""
        request = VerifyRequest(
            request_id=self._state.request.request_id,
            policy_id=self._state.request.policy_id,
            source_data=self._state.request.source_data,
            ai_output=payload,
            repair=self._state.request.repair,
        )
        return VerifierEngine.verify(request, self._state.policy)

    @staticmethod
    def _blocking_count(resp: VerifyResponse | None) -> int:
        if resp is None:
            return 0
        return sum(1 for v in resp.violations if v.severity == Severity.BLOCKING)

    @staticmethod
    def _blocking_invariant_ids(resp: VerifyResponse | None) -> set[str]:
        if resp is None:
            return set()
        return {v.invariant_id for v in resp.violations if v.severity == Severity.BLOCKING}

    def _build_lineage(self, final_payload: Any) -> RepairLineage:
        return RepairLineage(
            original_output_hash=self._state.original_output_hash,
            final_output_hash=sha256_hex(canonical_json(final_payload.payload)),
            total_attempts=self._state.attempts,
            aborted_reason=self._state.aborted_reason,
            attempts=list(self._state.attempt_records),
        )

    def _extract_failed_nodes(
        self,
    ) -> tuple[list[RuleViolation], dict[str, Any]]:
        """Collect failing violations + a minimal ground-truth slice.

        Only fields referenced by failing invariants are included — never
        the full raw source record (clean-room / token safety).
        """
        broken = [v for v in self._state.violations]
        fact_graph = FactGraphBuilder.build(self._state.request.source_data)
        source = fact_graph.normalized_source

        slice_: dict[str, Any] = {}
        error_codes = {v.error_code for v in broken}
        if ErrorCode.PHANTOM_CITATION in error_codes:
            slice_["valid_entity_ids"] = sorted(fact_graph.entity_ids)
        if ErrorCode.VARIANCE_DRIFT in error_codes:
            for key in ("baseline_amount", "current_amount"):
                if key in source:
                    slice_[key] = source[key]
        if error_codes & {ErrorCode.INVARIANT_MISMATCH, ErrorCode.MISSING_CLAIM_FIELD}:
            if fact_graph.line_items:
                slice_["line_items"] = fact_graph.line_items
            for key in ("tax_rate", "tax_amount", "discount_amount", "subtotal", "grand_total"):
                if key in source:
                    slice_[key] = source[key]
        for v in broken:
            path = v.claim_path.lstrip("$.")
            if path in source:
                slice_[path] = source[path]
        payload = self._state.best_payload.payload
        if isinstance(payload, str):
            scope = repair_scope(broken, self._state.policy)
            slice_["editable_lines"] = editable_markdown_lines(payload, broken, scope)
        return broken, slice_

    async def _surgical_patch_step(
        self,
        broken_nodes: list[RuleViolation],
        ground_truth_slice: dict[str, Any],
    ) -> None:
        """Ask the provider for a patch, enforce monotonicity, and record lineage."""
        result: RepairLLMResult = await self._state.provider.repair_nodes(
            broken_nodes=broken_nodes,
            ground_truth_slice=ground_truth_slice,
            current_payload=self._state.best_payload,
            output_format=self._state.request.ai_output.format,
        )

        self._state.attempts += 1
        self._state.repair_tokens_used += result.prompt_tokens + result.completion_tokens

        before_blocking = self._blocking_count(self._state.best_response)
        try:
            candidate_payload, scope_error = self._merge_patch(
                self._state.best_payload, result.patched_payload
            )
        except PatchRejectedError as exc:
            self._record_attempt(
                broken_nodes, result, before_blocking, before_blocking, str(exc)
            )
            return
        candidate_resp = await asyncio.to_thread(self._verify_payload, candidate_payload)

        after_blocking = self._blocking_count(candidate_resp)
        before_ids = self._blocking_invariant_ids(self._state.best_response)
        after_ids = self._blocking_invariant_ids(candidate_resp)
        regressed_ids = sorted(after_ids - before_ids)

        rejection_reason: str | None = None
        if regressed_ids:
            rejection_reason = f"Regression in invariant(s): {regressed_ids}"
        elif scope_error:
            rejection_reason = scope_error
        elif after_blocking >= before_blocking:
            rejection_reason = (
                f"Non-monotonic: blocking failures {before_blocking} -> {after_blocking}"
            )
        self._record_attempt(
            broken_nodes, result, before_blocking, after_blocking, rejection_reason
        )
        if rejection_reason is not None:
            return

        self._state.best_payload = candidate_payload
        self._state.violations = list(candidate_resp.violations)

        if candidate_resp.status == VerificationStatus.PASS:
            receipt_payload = canonical_json(
                [v.model_dump(mode="json") for v in candidate_resp.violations]
            )
            sig = sha256_hex(
                f"{candidate_resp.idempotency_key}:{VerificationStatus.REPAIRED.value}:"
                f"{receipt_payload}:{candidate_resp.verified_at.isoformat()}"
            )
            candidate_resp = candidate_resp.model_copy(
                update={
                    "status": VerificationStatus.REPAIRED,
                    "receipt_signature": sig,
                    "repair_lineage": self._build_lineage(candidate_payload),
                    "repaired_output": candidate_payload,
                }
            )
            self._state.status = VerificationStatus.REPAIRED
        else:
            self._state.status = VerificationStatus.FAIL

        self._state.best_response = candidate_resp

    def _record_attempt(
        self,
        broken_nodes: list[RuleViolation],
        result: RepairLLMResult,
        before_blocking: int,
        after_blocking: int,
        rejection_reason: str | None,
    ) -> None:
        """Append one attempt to the lineage; no rejection reason means accepted."""
        patch = result.patched_payload
        self._state.attempt_records.append(
            RepairAttemptRecord(
                attempt_number=self._state.attempts,
                target_nodes=[v.invariant_id for v in broken_nodes],
                patch_diff=canonical_json(patch) if isinstance(patch, dict) else str(patch),
                violations_before=before_blocking,
                violations_after=after_blocking,
                accepted=rejection_reason is None,
                rejection_reason=rejection_reason,
            )
        )

    def _merge_patch(
        self, current: AIOutputInput, patch: dict[str, Any] | str
    ) -> tuple[AIOutputInput, str | None]:
        """Apply a patch; return the candidate and a scope error, if any.

        Raises ``PatchRejectedError`` when no candidate can be built at all.
        """
        scope = repair_scope(self._state.violations, self._state.policy)
        if isinstance(current.payload, str):
            text = apply_markdown_patch(current.payload, patch, self._state.violations, scope)
            return AIOutputInput(format=current.format, payload=text), None

        merged = apply_json_patch(current.payload, patch)
        stray = out_of_scope_paths(current.payload, merged, scope)
        error = f"Edit outside failing claims: {stray}" if stray else None
        return AIOutputInput(format=current.format, payload=merged), error

    # ------------------------------------------------------------------ #
    # Terminal nodes
    # ------------------------------------------------------------------ #

    def _handle_exhausted(self, broken_nodes: list[RuleViolation]) -> VerifyResponse:
        """Honor FAIL_CLOSED vs FAIL_OPEN when repair budget is exhausted."""
        if self._state.failure_mode == "FAIL_OPEN":
            return self._fail_open_node(broken_nodes)
        return self._fail_closed_node(broken_nodes)

    def _fail_open_node(self, broken_nodes: list[RuleViolation]) -> VerifyResponse:
        """Return last best output with a WARNING when failure_mode=FAIL_OPEN."""
        base = self._state.best_response
        if base is None:
            raise VerificationEvaluationError("Repair graph ended without a verification response.")
        warning = RuleViolation(
            invariant_id="REPAIR-EXHAUSTED",
            severity=Severity.WARNING,
            error_code=ErrorCode.REPAIR_EXHAUSTED,
            claim_path="$.repair",
            claimed_value=str(self._state.attempts),
            expected_value=str(self._state.max_attempts),
            message=(
                f"FAIL_OPEN: {self._state.aborted_reason}; "
                f"returning last best output with {len(broken_nodes)} remaining violation(s)."
            ),
        )
        violations = list(base.violations) + [warning]
        summary = base.summary.model_copy(
            update={
                "total_rules_checked": base.summary.total_rules_checked + 1,
                "warnings": base.summary.warnings + 1,
            }
        )
        resp = base.model_copy(
            update={
                "status": VerificationStatus.FAIL,
                "violations": violations,
                "summary": summary,
                "repair_lineage": self._build_lineage(self._state.best_payload),
            }
        )
        self._state.status = VerificationStatus.FAIL
        self._state.best_response = resp
        return resp

    def _fail_closed_node(self, broken_nodes: list[RuleViolation]) -> VerifyResponse:
        """Exhausted retries -> FAIL_CLOSED, never leak unverified claims."""
        exhausted = RuleViolation(
            invariant_id="REPAIR-EXHAUSTED",
            severity=Severity.BLOCKING,
            error_code=ErrorCode.REPAIR_EXHAUSTED,
            claim_path="$.repair",
            claimed_value=str(self._state.attempts),
            expected_value=str(self._state.max_attempts),
            message=(
                f"Surgical repair exhausted ({self._state.aborted_reason}); "
                f"{len(broken_nodes)} invariant(s) still failing."
            ),
        )
        base = self._state.best_response
        violations = list(base.violations) if base else []
        violations.append(exhausted)

        source_hash = sha256_hex(canonical_json(self._state.request.source_data))
        output_hash = sha256_hex(canonical_json(self._state.best_payload.payload))
        policy_hash = self._state.policy.policy_hash or sha256_hex(
            canonical_json(
                self._state.policy.model_dump(exclude={"policy_hash"}, mode="json")
            )
        )

        idempotency_key = sha256_hex(f"{source_hash}:{output_hash}:{policy_hash}")
        verified_at = base.verified_at if base else datetime.now(UTC)
        receipt_payload = canonical_json([v.model_dump(mode="json") for v in violations])
        receipt_signature = sha256_hex(
            f"{idempotency_key}:{VerificationStatus.FAIL_CLOSED.value}:"
            f"{receipt_payload}:{verified_at.isoformat()}"
        )

        resp = VerifyResponse(
            status=VerificationStatus.FAIL_CLOSED,
            idempotency_key=idempotency_key,
            source_hash=source_hash,
            output_hash=output_hash,
            policy_hash=policy_hash,
            receipt_signature=receipt_signature,
            summary=VerificationSummary(
                total_rules_checked=len(violations),
                passed=0,
                warnings=0,
                blocking_failures=len(violations),
            ),
            violations=violations,
            repair_lineage=self._build_lineage(self._state.best_payload),
            latency_ms=0.0,
            verified_at=verified_at,
        )
        self._state.status = VerificationStatus.FAIL_CLOSED
        self._state.best_response = resp
        return resp

    def _build_fail_response(self) -> VerifyResponse:
        base = self._state.best_response
        if base is None:
            raise VerificationEvaluationError("Repair graph ended without a verification response.")
        return base
