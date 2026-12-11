"""Unit tests for bounded surgical repair (mocked LLM, 100% offline)."""

from __future__ import annotations

import importlib
import json

import pytest

from proofgate import (
    AIOutputInput,
    VerificationStatus,
    VerifyRequest,
    load_policy_from_dict,
)
from proofgate.models import RepairConfig, VerificationPolicy
from proofgate.repair import FakeRepairProvider, SurgicalRepairGraph
from tests.unit.test_redis_lock_and_ledger import (
    _make_request,
    _restore_app_module,
    _setup_app_context,
)

app_module = importlib.import_module("proofgate.api.app")

POLICY_RAW = {
    "policy_name": "test_policy",
    "numeric_tolerances": {"currency_abs_tolerance": 0.01, "percentage_abs_tolerance": 0.05},
    "invariants": [
        {
            "id": "INV-001",
            "name": "sum_matches_subtotal",
            "expr": "abs(sum(line_items.amount) - claim.subtotal) <= 0.01",
            "severity": "BLOCKING",
        },
        {
            "id": "INV-004",
            "name": "citation_record_exists",
            "check_type": "GROUNDING_REF",
            "target_fields": ["cited_skus"],
            "severity": "BLOCKING",
        },
    ],
}

SOURCE = {
    "invoice_id": "INV-1",
    "line_items": [{"sku": "SKU-101", "amount": "100.00"}],
}


def _policy() -> VerificationPolicy:
    return load_policy_from_dict(POLICY_RAW)


def test_repair_prompt_includes_actionable_violation_details():
    """The LLM prompt must carry claim_path, claimed and expected values, bounded."""
    from proofgate.models import ErrorCode, RuleViolation, Severity
    from proofgate.repair.provider import OpenAICompatibleProvider

    violation = RuleViolation(
        invariant_id="INV-002",
        severity=Severity.BLOCKING,
        error_code=ErrorCode.INVARIANT_MISMATCH,
        claim_path="$.grand_total",
        claimed_value="3250.00",
        expected_value="3200.00",
        message="Grand total mismatch",
    )
    prompt = OpenAICompatibleProvider._build_prompt(
        [violation], {"grand_total": "3200.00"}, {"grand_total": 3250.0}, "json"
    )
    assert "INV-002" in prompt
    assert "$.grand_total" in prompt
    assert "3250.00" in prompt
    assert "3200.00" in prompt

    # Oversized AI-controlled values are truncated to bound the prompt.
    huge = violation.model_copy(update={"claimed_value": "x" * 500})
    bounded = OpenAICompatibleProvider._build_prompt([huge], {}, {}, "json")
    assert "x" * 121 not in bounded


def _request(subtotal: float, cited_skus: list[str] | None = None) -> VerifyRequest:
    payload: dict = {"subtotal": subtotal}
    if cited_skus is not None:
        payload["cited_skus"] = cited_skus
    return VerifyRequest(
        request_id="req_repair",
        policy_id="test",
        source_data=SOURCE,
        ai_output=AIOutputInput(format="json", payload=payload),
        repair=RepairConfig(enabled=True, max_attempts=2),
    )


@pytest.mark.asyncio
async def test_bad_subtotal_repairs_in_one_attempt_preserves_passing_sections():
    provider = FakeRepairProvider(patch={"subtotal": 100.00})
    graph = SurgicalRepairGraph(_request(999.00), _policy(), provider)

    resp = await graph.run()

    assert resp.status == VerificationStatus.REPAIRED
    assert resp.summary.blocking_failures == 0
    assert resp.violations == []
    assert provider.calls  # provider was consulted exactly as needed


@pytest.mark.asyncio
async def test_persistently_bad_math_hits_max_attempts_fail_closed():
    provider = FakeRepairProvider(always_fail=True)
    graph = SurgicalRepairGraph(_request(999.00), _policy(), provider)

    resp = await graph.run()

    assert resp.status == VerificationStatus.FAIL_CLOSED
    assert any(v.error_code.value == "PG_REPAIR_EXHAUSTED" for v in resp.violations)
    assert provider.calls


@pytest.mark.asyncio
async def test_phantom_citation_introduced_by_repair_is_caught_on_reverify():
    provider = FakeRepairProvider(
        patch={"cited_skus": ["SKU-GHOST"]},  # phantom SKU not in source
    )
    graph = SurgicalRepairGraph(
        _request(999.00, cited_skus=["SKU-101"]), _policy(), provider
    )

    resp = await graph.run()

    # Initial state fails subtotal; after patch introduces ghost citation, re-verify fails.
    # With max_attempts=2 and always-returning-ghost, ends FAIL_CLOSED.
    assert resp.status == VerificationStatus.FAIL_CLOSED
    assert resp.repair_lineage is not None
    assert not resp.repair_lineage.attempts[0].accepted
    assert "Regression" in (resp.repair_lineage.attempts[0].rejection_reason or "")


@pytest.mark.asyncio
async def test_api_verify_with_repair_persists_repaired_flag_and_receipt():
    _, _, pg_conn, redis_client = _setup_app_context()
    original_provider = getattr(app_module, "repair_provider", None)
    app_module.repair_provider = FakeRepairProvider(
        patch={"grand_total": 110.00, "cited_skus": ["SKU-101"]}
    )
    try:
        body = json.dumps(
            {
                "request_id": "req_api_repair_v2",
                "policy_id": "default_policies",
                "source_data": {
                    "invoice_id": "INV-1",
                    "line_items": [{"sku": "SKU-101", "amount": "100.00"}],
                    "tax_rate": "0.10",
                    "discount_amount": "0.00",
                },
                "ai_output": {
                    "format": "json",
                    "payload": {
                        "cited_invoice_id": "INV-1",
                        "cited_skus": ["SKU-101"],
                        "subtotal": 100.00,
                        "tax_amount": 10.00,
                        "discount_amount": 0.00,
                        "grand_total": 999.00,
                    },
                },
                "repair": {"enabled": True, "max_attempts": 2},
            }
        ).encode("utf-8")

        resp = await app_module.verify_endpoint(_make_request(body))
        assert resp.status_code == 200
        data = json.loads(resp.body)
        assert data["status"] == "REPAIRED"
        assert data["repaired_output"] is not None
        assert len(pg_conn.violations) == 1
        assert pg_conn.violations[0]["repaired"] is True

        # Repair requests hold the mutex with the extended TTL so a slow LLM
        # round-trip cannot let a duplicate worker in mid-repair.
        lock_set = next(c for c in redis_client.set_calls if c[0].startswith("pg:lock:"))
        assert lock_set[2]["px"] == app_module.REPAIR_LOCK_TTL_MS

        receipt = await app_module.get_receipt(data["idempotency_key"])
        assert receipt.status_code == 200
        assert json.loads(receipt.body)["status"] == "REPAIRED"
        assert json.loads(receipt.body)["violations"] == []
    finally:
        app_module.repair_provider = original_provider
        _restore_app_module()
