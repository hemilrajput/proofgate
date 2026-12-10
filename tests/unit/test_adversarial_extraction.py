"""Adversarial extraction, coverage, and rounding edge-case tests."""

from __future__ import annotations

from pathlib import Path

from proofgate import AIOutputInput, VerificationStatus, VerifyRequest, load_policy, verify

DEFAULT_POLICY = Path("config/default_policies.yaml")


def test_coverage_metric_json_vs_markdown():
    policy = load_policy(DEFAULT_POLICY)
    source = {
        "invoice_id": "INV-1",
        "line_items": [{"sku": "SKU-1", "amount": "100.00"}],
        "tax_rate": "0.10",
        "discount_amount": "0.00",
    }

    json_resp = verify(
        VerifyRequest(
            request_id="cov-json",
            policy_id="default_policies",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={
                    "cited_invoice_id": "INV-1",
                    "cited_skus": ["SKU-1"],
                    "subtotal": 100.00,
                    "tax_amount": 10.00,
                    "discount_amount": 0.00,
                    "grand_total": 110.00,
                },
            ),
        ),
        policy,
    )
    assert json_resp.coverage is not None
    assert json_resp.coverage.coverage_ratio == 1.0

    md_with_extra_numbers = """
    Invoice [INV-1] for SKU-1.
    Note: 3 boxes shipped on 2026-12-10, tracking 99887766.
    - **Subtotal**: $100.00
    - **Tax**: $10.00
    - **Discount**: $0.00
    - **Grand Total**: $110.00
    """
    md_resp = verify(
        VerifyRequest(
            request_id="cov-md",
            policy_id="default_policies",
            source_data=source,
            ai_output=AIOutputInput(format="markdown", payload=md_with_extra_numbers),
        ),
        policy,
    )
    assert md_resp.coverage is not None
    assert 0.0 < md_resp.coverage.coverage_ratio <= 1.0
    assert md_resp.coverage.total_numeric_tokens >= 4


def test_adversarial_rounding_boundary():
    policy = load_policy(DEFAULT_POLICY)
    source = {
        "invoice_id": "INV-RND",
        "line_items": [{"sku": "SKU-1", "amount": "100.00"}],
        "tax_rate": "0.10",
        "discount_amount": "0.00",
    }

    # Within 0.01 tolerance -> PASS
    ok = verify(
        VerifyRequest(
            request_id="rnd-1",
            policy_id="default_policies",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={
                    "cited_invoice_id": "INV-RND",
                    "cited_skus": ["SKU-1"],
                    "subtotal": 100.00,
                    "tax_amount": 10.00,
                    "discount_amount": 0.00,
                    "grand_total": 110.01,
                },
            ),
        ),
        policy,
    )
    assert ok.status == VerificationStatus.PASS

    # Outside 0.01 tolerance -> FAIL
    bad = verify(
        VerifyRequest(
            request_id="rnd-2",
            policy_id="default_policies",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={
                    "cited_invoice_id": "INV-RND",
                    "cited_skus": ["SKU-1"],
                    "subtotal": 100.00,
                    "tax_amount": 10.00,
                    "discount_amount": 0.00,
                    "grand_total": 110.05,
                },
            ),
        ),
        policy,
    )
    assert bad.status == VerificationStatus.FAIL
