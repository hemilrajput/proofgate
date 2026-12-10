"""Unit tests for SurgicalRepairGraph guardrails, monotonicity, and lineage."""

from __future__ import annotations

import pytest

from proofgate.models import (
    AIOutputInput,
    CheckType,
    InvariantRule,
    NumericTolerances,
    RepairConfig,
    Severity,
    VerificationPolicy,
    VerificationStatus,
    VerifyRequest,
)
from proofgate.repair.graph import SurgicalRepairGraph
from proofgate.repair.provider import FakeRepairProvider


def _policy() -> VerificationPolicy:
    return VerificationPolicy(
        policy_id="guardrail-test-policy",
        policy_name="Guardrail Test Policy",
        tolerances=NumericTolerances(currency_abs=0.01),
        invariants=[
            InvariantRule(
                id="INV-SUBTOTAL",
                name="Subtotal Check",
                check_type=CheckType.AST_EXPR,
                expr="abs(claim.subtotal - source.subtotal) <= 0.01",
                severity=Severity.BLOCKING,
            ),
            InvariantRule(
                id="INV-CITATIONS",
                name="Citation Grounding",
                check_type=CheckType.GROUNDING_REF,
                claim_path="$.cited_skus",
                source_path="$.line_items[*].sku",
                severity=Severity.BLOCKING,
            ),
        ],
    )


def _request(
    subtotal: float,
    cited_skus: list[str],
    *,
    max_attempts: int = 2,
    max_tokens: int | None = None,
    failure_mode: str = "FAIL_CLOSED",
) -> VerifyRequest:
    return VerifyRequest(
        request_id="req-guardrail-1",
        policy_id="guardrail-test-policy",
        source_data={
            "subtotal": 100.0,
            "line_items": [{"sku": "SKU-101", "qty": 2, "unit_price": 50.0}],
        },
        ai_output=AIOutputInput(
            format="json",
            payload={"subtotal": subtotal, "cited_skus": cited_skus},
        ),
        repair=RepairConfig(
            enabled=True,
            max_attempts=max_attempts,
            max_tokens=max_tokens,
            failure_mode=failure_mode,
        ),
    )


@pytest.mark.asyncio
async def test_monotonic_patch_accepted_and_lineage_recorded():
    provider = FakeRepairProvider(patch={"subtotal": 100.0})
    graph = SurgicalRepairGraph(_request(999.0, ["SKU-101"]), _policy(), provider)

    resp = await graph.run()

    assert resp.status == VerificationStatus.REPAIRED
    assert resp.repair_lineage is not None
    assert resp.repair_lineage.total_attempts == 1
    assert resp.repair_lineage.original_output_hash != resp.repair_lineage.final_output_hash
    assert resp.repair_lineage.attempts[0].accepted is True
    assert resp.repair_lineage.attempts[0].violations_before == 1
    assert resp.repair_lineage.attempts[0].violations_after == 0


@pytest.mark.asyncio
async def test_regression_patch_rejected_and_rolled_back():
    # Fixes subtotal (100.0) but breaks cited_skus (SKU-GHOST) -> non-monotonic regression.
    provider = FakeRepairProvider(patch={"subtotal": 100.0, "cited_skus": ["SKU-GHOST"]})
    graph = SurgicalRepairGraph(
        _request(999.0, ["SKU-101"], max_attempts=2, failure_mode="FAIL_CLOSED"),
        _policy(),
        provider,
    )

    resp = await graph.run()

    assert resp.status == VerificationStatus.FAIL_CLOSED
    assert resp.repair_lineage is not None
    assert resp.repair_lineage.total_attempts == 2
    assert resp.repair_lineage.original_output_hash == resp.repair_lineage.final_output_hash
    assert all(not a.accepted for a in resp.repair_lineage.attempts)
    assert "INV-CITATIONS" in (resp.repair_lineage.attempts[0].rejection_reason or "")


@pytest.mark.asyncio
async def test_exhausted_attempts_honors_fail_closed_and_fail_open():
    provider = FakeRepairProvider(patch={"subtotal": 888.0})

    closed_resp = await SurgicalRepairGraph(
        _request(999.0, ["SKU-101"], max_attempts=2, failure_mode="FAIL_CLOSED"),
        _policy(),
        provider,
    ).run()
    assert closed_resp.status == VerificationStatus.FAIL_CLOSED
    assert closed_resp.repair_lineage is not None
    assert "max_attempts" in (closed_resp.repair_lineage.aborted_reason or "")

    open_resp = await SurgicalRepairGraph(
        _request(999.0, ["SKU-101"], max_attempts=2, failure_mode="FAIL_OPEN"),
        _policy(),
        provider,
    ).run()
    assert open_resp.status == VerificationStatus.FAIL
    assert open_resp.repair_lineage is not None
    assert "max_attempts" in (open_resp.repair_lineage.aborted_reason or "")
    assert any(
        v.error_code.value == "PG_REPAIR_EXHAUSTED" and v.severity == Severity.WARNING
        for v in open_resp.violations
    )
