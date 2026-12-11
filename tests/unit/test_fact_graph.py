"""Unit tests for canonical hashing and FactGraphBuilder."""

from __future__ import annotations

from decimal import Decimal

from proofgate.graph.builder import FactGraphBuilder


def test_source_hash_is_order_invariant() -> None:
    payload_a = {"invoice_id": "INV-1", "line_items": [{"sku": "A", "amount": 10}], "tax": 1}
    payload_b = {"tax": 1, "line_items": [{"amount": 10, "sku": "A"}], "invoice_id": "INV-1"}

    graph_a = FactGraphBuilder.build(payload_a)
    graph_b = FactGraphBuilder.build(payload_b)

    assert graph_a.source_hash == graph_b.source_hash
    assert len(graph_a.source_hash) == 64


def test_normalizes_decimals_and_extracts_nested_entity_ids() -> None:
    source = {
        "invoice_id": "INV-2026-01",
        "customer": {"customer_id": "CUST-88"},
        "line_items": [
            {"sku": "SKU-101", "amount": "150.25", "qty": 2},
            {"sku": "SKU-205", "amount": 49.75, "qty": 1},
        ],
    }

    graph = FactGraphBuilder.build(source)

    assert graph.line_items[0]["amount"] == Decimal("150.25")
    assert graph.line_items[1]["amount"] == Decimal("49.75")
    assert graph.entity_ids == frozenset({"INV-2026-01", "CUST-88", "SKU-101", "SKU-205"})


def test_to_decimal_normalizes_comma_grouped_numbers() -> None:
    from proofgate.graph.builder import to_decimal

    assert to_decimal("1,234.56") == Decimal("1234.56")
    assert to_decimal("-1,000") == Decimal("-1000")
    # Ambiguous/non-numeric strings stay untouched.
    assert to_decimal("1,2,3") == "1,2,3"
    assert to_decimal("INV-2026-01") == "INV-2026-01"
