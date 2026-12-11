"""Unit tests for VerifierEngine and YAML policy enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest

from proofgate import (
    AIOutputInput,
    ErrorCode,
    PolicySecurityError,
    VerificationStatus,
    VerifyRequest,
    load_policy,
    load_policy_from_dict,
    verify,
)

DEFAULT_POLICY_PATH = Path(__file__).resolve().parents[2] / "config" / "default_policies.yaml"


def _base_source() -> dict:
    return {
        "invoice_id": "INV-2026-0042",
        "currency": "USD",
        "line_items": [
            {"sku": "SKU-101", "qty": 2, "unit_price": "150.00", "amount": "300.00"},
            {"sku": "SKU-205", "qty": 1, "unit_price": "120.50", "amount": "120.50"},
        ],
        "tax_rate": "0.10",
        "discount_amount": "20.50",
    }


def _valid_ai_payload() -> dict:
    return {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
    }


def test_clean_audit_passes_with_deterministic_receipt() -> None:
    policy = load_policy(DEFAULT_POLICY_PATH)
    req = VerifyRequest(
        request_id="req_clean_1",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=_valid_ai_payload()),
    )

    resp1 = verify(req, policy)
    resp2 = verify(req, policy)

    assert resp1.status == VerificationStatus.PASS
    assert resp1.summary.blocking_failures == 0
    assert resp1.summary.warnings == 0
    assert resp1.summary.total_rules_checked == 7
    assert resp1.violations == []
    assert resp1.idempotency_key == resp2.idempotency_key


def test_catches_subtotal_and_grand_total_drift() -> None:
    policy = load_policy(DEFAULT_POLICY_PATH)
    bad_payload = _valid_ai_payload() | {"grand_total": 490.00}
    req = VerifyRequest(
        request_id="req_math_fail",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=bad_payload),
    )

    resp = verify(req, policy)

    assert resp.status == VerificationStatus.FAIL
    assert resp.summary.blocking_failures == 1
    assert resp.violations[0].invariant_id == "INV-002"
    assert resp.violations[0].error_code == ErrorCode.INVARIANT_MISMATCH


def test_catches_line_item_subtotal_lie_even_if_total_is_self_consistent() -> None:
    policy = load_policy(DEFAULT_POLICY_PATH)
    bad_payload = _valid_ai_payload() | {"subtotal": 500.00, "grand_total": 521.55}
    req = VerifyRequest(
        request_id="req_subtotal_lie",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=bad_payload),
    )

    resp = verify(req, policy)

    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-001" for v in resp.violations)


def test_catches_phantom_citations() -> None:
    policy = load_policy(DEFAULT_POLICY_PATH)
    bad_payload = _valid_ai_payload() | {
        "cited_invoice_id": "INV-FAKE-999",
        "cited_skus": ["SKU-101", "SKU-GHOST"],
    }
    req = VerifyRequest(
        request_id="req_phantom",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=bad_payload),
    )

    resp = verify(req, policy)

    assert resp.status == VerificationStatus.FAIL
    assert len(resp.violations) == 2
    assert all(v.error_code == ErrorCode.PHANTOM_CITATION for v in resp.violations)
    assert {v.claimed_value for v in resp.violations} == {"INV-FAKE-999", "SKU-GHOST"}


def test_catches_negative_billed_amounts() -> None:
    policy = load_policy(DEFAULT_POLICY_PATH)
    bad_payload = _valid_ai_payload() | {"discount_amount": -10.0}
    req = VerifyRequest(
        request_id="req_neg",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=bad_payload),
    )

    resp = verify(req, policy)

    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-003" for v in resp.violations)


def test_catches_variance_percentage_drift_when_present() -> None:
    policy = load_policy(DEFAULT_POLICY_PATH)
    source = _base_source() | {"baseline_amount": "1000.00", "current_amount": "850.00"}
    bad_payload = _valid_ai_payload() | {"reported_variance_pct": 15.0}  # Flipped sign!
    req = VerifyRequest(
        request_id="req_var",
        policy_id="standard_audit_report",
        source_data=source,
        ai_output=AIOutputInput(format="json", payload=bad_payload),
    )

    resp = verify(req, policy)

    # INV-005 is WARNING in default policy, so PASS with 1 warning
    assert resp.status == VerificationStatus.PASS
    assert resp.summary.warnings == 1
    assert resp.violations[0].invariant_id == "INV-005"
    assert resp.violations[0].error_code == ErrorCode.VARIANCE_DRIFT


def test_missing_claim_field_fails_closed() -> None:
    policy = load_policy(DEFAULT_POLICY_PATH)
    incomplete_payload = {"subtotal": 420.50}
    req = VerifyRequest(
        request_id="req_missing",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=incomplete_payload),
    )

    resp = verify(req, policy)

    assert resp.status == VerificationStatus.FAIL
    assert any(v.error_code == ErrorCode.MISSING_CLAIM_FIELD for v in resp.violations)


def test_line_items_match_source_passes() -> None:
    """Claim line items matching source amounts pass INV-008."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
        "items": [
            {"sku": "SKU-101", "amount": 300.00},
            {"sku": "SKU-205", "amount": 120.50},
        ],
    }
    req = VerifyRequest(
        request_id="req_line_match_ok",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.PASS
    assert not any(v.invariant_id == "INV-008" for v in resp.violations)


def test_wrong_line_item_amount_fails_inv008() -> None:
    """A claim line item with wrong amount fails INV-008."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
        "items": [
            {"sku": "SKU-101", "amount": 999.00},  # should be 300.00
            {"sku": "SKU-205", "amount": 120.50},
        ],
    }
    req = VerifyRequest(
        request_id="req_line_match_bad",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-008" for v in resp.violations)


def test_phantom_line_item_fails_inv008() -> None:
    """A claim line item with SKU not in source fails INV-008."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
        "items": [
            {"sku": "SKU-101", "amount": 300.00},
            {"sku": "SKU-999", "amount": 50.00},  # phantom SKU
        ],
    }
    req = VerifyRequest(
        request_id="req_line_phantom",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-008" for v in resp.violations)


def test_prose_amount_matches_grand_total_passes_inv009() -> None:
    """A prose amount matching grand total passes INV-009."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
        "prose_amounts": [442.05],
    }
    req = VerifyRequest(
        request_id="req_prose_ok",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.PASS
    assert not any(v.invariant_id == "INV-009" for v in resp.violations)


def test_wrong_prose_amount_fails_inv009() -> None:
    """A prose amount not matching grand total fails INV-009."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
        "prose_amounts": [9999999.00],  # should be 442.05
    }
    req = VerifyRequest(
        request_id="req_prose_bad",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-009" for v in resp.violations)


def test_no_prose_amounts_skips_inv009() -> None:
    """Without prose_amounts in claims, INV-009 is skipped (when_present)."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
    }
    req = VerifyRequest(
        request_id="req_prose_none",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.PASS
    assert not any(v.invariant_id == "INV-009" for v in resp.violations)


def test_inv009_does_not_crash_on_non_numeric_prose() -> None:
    """INV-009 returns FAIL instead of crashing when prose_amounts has non-numeric values."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
        "prose_amounts": [None, "not_a_number"],
    }
    req = VerifyRequest(
        request_id="req_prose_non_numeric",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-009" for v in resp.violations)


def test_markdown_total_kv_extracts_prose_amount() -> None:
    """Markdown 'Total: $9,999,999' (unrecognized label) fails INV-009 via prose extraction."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    source = {
        "invoice_id": "INV-1",
        "line_items": [{"sku": "SKU-1", "amount": "100.00"}],
        "tax_rate": "0.10",
        "discount_amount": "0.00",
        "grand_total": "110.00",
    }
    md = """Invoice [INV-1]
- Subtotal: $100.00
- Tax: $10.00
- Discount: $0.00
- Grand Total: $110.00

Total: $9,999,999"""
    req = VerifyRequest(
        request_id="req_md_prose_bad",
        policy_id="standard_audit_report",
        source_data=source,
        ai_output=AIOutputInput(format="markdown", payload=md),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-009" for v in resp.violations)


def test_wrong_tax_amount_fails_inv006() -> None:
    """Wrong tax_amount vs subtotal*tax_rate fails INV-006 even if grand_total is self-consistent."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    # Source: subtotal=420.50, tax_rate=0.10 -> expected tax=42.05
    # Claim: tax=500.00 but grand_total kept equation-consistent (420.50+500-20.50=900.00)
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 500.00,  # should be 42.05
        "discount_amount": 20.50,
        "grand_total": 900.00,  # equation-consistent: 420.50 + 500.00 - 20.50
    }
    req = VerifyRequest(
        request_id="req_tax_wrong",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-006" for v in resp.violations)


def test_wrong_discount_amount_fails_inv007() -> None:
    """Wrong discount_amount vs source fails INV-007 even if grand_total is self-consistent."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    # Source: discount_amount=20.50
    # Claim: discount=500.00 but grand_total kept equation-consistent
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101", "SKU-205"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 500.00,  # should be 20.50
        "grand_total": -37.45,  # equation-consistent: 420.50 + 42.05 - 500.00
    }
    req = VerifyRequest(
        request_id="req_discount_wrong",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-007" for v in resp.violations)


def test_missing_source_line_item_fails_inv008() -> None:
    """Source line item missing from claim fails INV-008 (source→claim direction)."""
    policy = load_policy(DEFAULT_POLICY_PATH)
    # Source has SKU-101 and SKU-205, claim only mentions SKU-101
    payload = {
        "cited_invoice_id": "INV-2026-0042",
        "cited_skus": ["SKU-101"],
        "subtotal": 420.50,
        "tax_amount": 42.05,
        "discount_amount": 20.50,
        "grand_total": 442.05,
        "items": [
            {"sku": "SKU-101", "amount": 300.00},
        ],
    }
    req = VerifyRequest(
        request_id="req_source_missing",
        policy_id="standard_audit_report",
        source_data=_base_source(),
        ai_output=AIOutputInput(format="json", payload=payload),
    )
    resp = verify(req, policy)
    assert resp.status == VerificationStatus.FAIL
    assert any(v.invariant_id == "INV-008" for v in resp.violations)


def test_malicious_policy_fails_fast_at_load_time() -> None:
    malicious = {
        "policy_name": "evil_policy",
        "invariants": [
            {
                "id": "EVIL-1",
                "name": "rce_attempt",
                "expr": "__import__('subprocess').getoutput('whoami')",
            }
        ],
    }
    with pytest.raises(PolicySecurityError):
        load_policy_from_dict(malicious)
