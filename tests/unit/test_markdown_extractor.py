"""Unit tests for deterministic MarkdownClaimExtractor."""

from __future__ import annotations

from decimal import Decimal

from proofgate import AIOutputInput, ErrorCode, VerificationStatus, VerifyRequest, load_policy, verify
from proofgate.extractor.markdown import MarkdownClaimExtractor
from proofgate.graph.builder import to_decimal
from pathlib import Path


def test_extracts_currency_negatives_and_commas() -> None:
    md = """
# Invoice Summary
- **Subtotal:** $1,420.50
- Tax Amount: USD 142.05
- Discount Amount: ($20.50)
- **Grand Total:** $1,542.05
- Reported Variance: -12.4%
"""
    extracted = MarkdownClaimExtractor.extract(md)

    assert to_decimal(extracted.claims["subtotal"]) == Decimal("1420.50")
    assert to_decimal(extracted.claims["tax_amount"]) == Decimal("142.05")
    assert to_decimal(extracted.claims["discount_amount"]) == Decimal("-20.50")
    assert to_decimal(extracted.claims["grand_total"]) == Decimal("1542.05")
    assert to_decimal(extracted.claims["reported_variance_pct"]) == Decimal("-12.4")
    assert extracted.source_spans["grand_total"] == (5, 5)


def test_extracts_markdown_tables_and_inline_citations() -> None:
    md = """
Report for [ID:INV-2026-0042] and order `ORD-9941`.

| SKU | Qty | Amount |
| --- | --- | --- |
| SKU-101 | 2 | $300.00 |
| SKU-205 | 1 | $120.50 |

- Subtotal: $420.50
- Tax Amount: $42.05
- Discount Amount: $20.50
- Grand Total: $442.05
"""
    extracted = MarkdownClaimExtractor.extract(md)

    assert len(extracted.claims["items"]) == 2
    assert extracted.claims["items"][0]["sku"] == "SKU-101"
    assert to_decimal(extracted.claims["items"][1]["amount"]) == Decimal("120.50")
    assert extracted.claims["cited_entities"] == ["INV-2026-0042", "ORD-9941", "SKU-101", "SKU-205"]
    assert extracted.source_spans["items"] == (3, 6)
    assert extracted.source_spans["items[0]"] == (5, 5)


def test_verifier_engine_verifies_clean_and_corrupted_markdown() -> None:
    policy = load_policy(Path(__file__).resolve().parents[2] / "config" / "default_policies.yaml")
    source = {
        "invoice_id": "INV-2026-0042",
        "line_items": [
            {"sku": "SKU-101", "qty": 2, "amount": "300.00"},
            {"sku": "SKU-205", "qty": 1, "amount": "120.50"},
        ],
        "discount_amount": "20.50",
    }

    clean_md = """
Summary for [ID:INV-2026-0042]:
| SKU | Qty | Amount |
| --- | --- | --- |
| SKU-101 | 2 | $300.00 |
| SKU-205 | 1 | $120.50 |

- Subtotal: $420.50
- Tax Amount: $42.05
- Discount Amount: $20.50
- Grand Total: $442.05
"""
    clean_req = VerifyRequest(
        request_id="req_md_ok",
        policy_id="standard_audit_report",
        source_data=source,
        ai_output=AIOutputInput(format="markdown", payload=clean_md),
    )
    clean_resp = verify(clean_req, policy)
    assert clean_resp.status == VerificationStatus.PASS
    assert clean_resp.summary.blocking_failures == 0

    bad_md = clean_md.replace("$442.05", "$499.00").replace("SKU-205", "SKU-GHOST")
    bad_req = VerifyRequest(
        request_id="req_md_bad",
        policy_id="standard_audit_report",
        source_data=source,
        ai_output=AIOutputInput(format="markdown", payload=bad_md),
    )
    bad_resp = verify(bad_req, policy)
    assert bad_resp.status == VerificationStatus.FAIL
    codes = {v.error_code for v in bad_resp.violations}
    assert ErrorCode.INVARIANT_MISMATCH in codes
    assert ErrorCode.PHANTOM_CITATION in codes
