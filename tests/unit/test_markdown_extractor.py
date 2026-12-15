"""Unit tests for the deterministic Markdown claim extractor (zero LLM)."""

from __future__ import annotations

from decimal import Decimal

from proofgate.extractor.markdown import MarkdownClaimExtractor


def _extract(text: str) -> dict:
    return MarkdownClaimExtractor().extract(text).claims


def test_extracts_kv_metrics_and_strips_currency():
    claims = _extract("- Subtotal: $420.50\n**Grand Total:** USD 442.05\nTax Amount: 42.05")
    assert claims["subtotal"] == Decimal("420.50")
    assert claims["grand_total"] == Decimal("442.05")
    assert claims["tax_amount"] == Decimal("42.05")


def test_extracts_negative_and_comma_formatted_currency():
    claims = _extract("Discount Amount: -$1,240.50")
    assert claims["discount_amount"] == Decimal("-1240.50")


def test_extracts_markdown_table_rows():
    text = (
        "| SKU | Qty | Amount |\n"
        "|-----|-----|--------|\n"
        "| SKU-101 | 2 | 300.00 |\n"
        "| SKU-205 | 1 | 120.50 |\n"
    )
    claims = _extract(text)
    assert claims["items"][0]["SKU"] == "SKU-101"
    assert claims["items"][0]["Qty"] == Decimal("2")
    assert claims["items"][0]["Amount"] == Decimal("300.00")
    assert claims["items"][0]["_source_lines"] == (3, 4)
    assert claims["items"][1]["Amount"] == Decimal("120.50")


def test_multiple_tables_are_merged_not_overwritten():
    """A later summary table must not hide an earlier line-items table."""
    text = (
        "| SKU | Amount |\n"
        "|-----|--------|\n"
        "| SKU-101 | 300.00 |\n"
        "\n"
        "| Metric | Value |\n"
        "|--------|-------|\n"
        "| Tax | 30.00 |\n"
    )
    claims = _extract(text)
    skus = [row.get("SKU") for row in claims["items"] if "SKU" in row]
    assert skus == ["SKU-101"]


def test_extracts_inline_citations():
    claims = _extract("See [ID:INV-2026-0042] and `SKU-205` for details.")
    assert "INV-2026-0042" in claims["cited_entities"]
    assert "SKU-205" in claims["cited_entities"]


def test_backticked_field_names_are_not_citations():
    """`grand_total` is a field name, not an entity citation."""
    claims = _extract("- `subtotal`: $100.00\n- `grand_total`: $110.00")
    assert "cited_entities" not in claims
    assert claims["subtotal"] == Decimal("100.00")
    assert claims["grand_total"] == Decimal("110.00")


def test_extracts_percent_variance():
    claims = _extract("Reported variance pct: +15.2%\nGrowth: -12.4%")
    assert claims["reported_variance_pct"] == Decimal("15.2")


def test_extracts_source_spans_provenance():
    result = MarkdownClaimExtractor().extract("- Subtotal: $10.00\nGrand Total: 20.00")
    assert result.source_spans["$.subtotal"] == (1, 1)
    assert result.source_spans["$.grand_total"] == (2, 2)


def test_empty_markdown_returns_empty_claims():
    result = MarkdownClaimExtractor().extract("")
    assert result.claims == {}
    assert result.source_spans == {}


def test_extracts_standalone_currency_amounts_from_prose():
    claims = _extract("The total we owe is $9,999,999.\nNo other figures here.")
    assert "prose_amounts" in claims
    assert Decimal("9999999") in claims["prose_amounts"]


def test_extracts_multiple_prose_amounts():
    claims = _extract("We owe $100.00 and also €50.00 for shipping.")
    assert "prose_amounts" in claims
    assert Decimal("100.00") in claims["prose_amounts"]
    assert Decimal("50.00") in claims["prose_amounts"]


def test_prose_amounts_not_extracted_from_kv_lines():
    claims = _extract("- Subtotal: $100.00\n- Grand Total: $110.00")
    assert "prose_amounts" not in claims


def test_extracts_multi_segment_entity_ids():
    """Entity IDs with multiple dash segments (INV-2026-1001) are extracted fully."""
    claims = _extract("See [INV-2026-1001] and `SKU-ABC-123` for details.")
    assert "INV-2026-1001" in claims["cited_entities"]
    assert "SKU-ABC-123" in claims["cited_entities"]


def test_extracts_standalone_multi_segment_entity_ids():
    """Standalone entity IDs with multiple dash segments are extracted."""
    claims = _extract("Order INV-2026-1001 shipped via SKU-ABC-123.")
    assert "INV-2026-1001" in claims["cited_entities"]
    assert "SKU-ABC-123" in claims["cited_entities"]


def test_extracts_prose_amounts_from_unrecognized_kv_lines():
    """Unrecognized KV labels (e.g. 'Total:', 'Grand:') still extract currency amounts as prose."""
    claims = _extract("Total: $420.50\nGrand: $1,234.56")
    assert "prose_amounts" in claims
    assert Decimal("420.50") in claims["prose_amounts"]
    assert Decimal("1234.56") in claims["prose_amounts"]


def test_extracts_negative_currency_from_kv_lines():
    """Negative currency in unrecognized KV lines is extracted as prose amount."""
    claims = _extract("Refund: -$25.00")
    assert "prose_amounts" in claims
    assert Decimal("25.00") in claims["prose_amounts"]


def test_conflicting_markdown_duplicate_claims_fails():
    """Conflicting duplicate claims in Markdown (P0-1) emit a blocking conflict violation."""
    from pathlib import Path

    from proofgate import (
        AIOutputInput,
        ErrorCode,
        VerificationStatus,
        VerifyRequest,
        load_policy,
        verify,
    )

    policy = load_policy(Path("config/default_policies.yaml"))
    src = {
        "invoice_id": "INV-1",
        "line_items": [{"sku": "SKU-101", "qty": 1, "unit_price": "100.00", "amount": "100.00"}],
        "tax_rate": "0.10",
        "discount_amount": "0.00",
    }
    md = "- Subtotal: $100.00\n- Grand total: $999.00\n- Grand total: $100.00\n- Tax: $10.00\n- Discount: $0.00"
    resp = verify(
        VerifyRequest(
            request_id="conflict-test",
            policy_id="default",
            source_data=src,
            ai_output=AIOutputInput(format="markdown", payload=md),
        ),
        policy,
    )
    assert resp.status == VerificationStatus.FAIL
    assert any(v.error_code == ErrorCode.CONFLICTING_CLAIM for v in resp.violations)
