"""Seeded synthetic benchmark generator producing 120 deterministic audit test cases."""

from __future__ import annotations

import json
import random
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

CATEGORIES = (
    "clean_baseline",
    "clean_markdown",
    "subtotal_drift",
    "tax_discount_error",
    "tax_rate_error",
    "discount_error",
    "line_item_error",
    "phantom_citation",
    "variance_flip",
    "negative_amount",
    "prose_amount_error",
)


def _q(val: Decimal) -> Decimal:
    return val.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _build_base_case(rng: random.Random, idx: int) -> tuple[dict[str, Any], dict[str, Any]]:
    invoice_id = f"INV-2026-{1000 + idx:04d}"
    item_count = rng.randint(2, 5)
    line_items: list[dict[str, Any]] = []
    skus: list[str] = []
    subtotal = Decimal("0.00")

    for j in range(item_count):
        sku = f"SKU-{100 + idx * 10 + j}"
        qty = rng.randint(1, 5)
        unit_price = Decimal(f"{rng.randint(20, 250)}.{rng.choice(['00', '25', '50', '75'])}")
        amount = _q(unit_price * qty)
        subtotal += amount
        skus.append(sku)
        line_items.append(
            {
                "sku": sku,
                "qty": qty,
                "unit_price": format(unit_price, "f"),
                "amount": format(amount, "f"),
            }
        )

    tax_rate = Decimal(rng.choice(["0.05", "0.08", "0.10", "0.18"]))
    tax_amount = _q(subtotal * tax_rate)
    discount_amount = Decimal(f"{rng.randint(5, 25)}.{rng.choice(['00', '50'])}")
    grand_total = _q(subtotal + tax_amount - discount_amount)

    baseline_amount = Decimal(f"{rng.randint(800, 3000)}.00")
    delta_pct = Decimal(rng.choice(["-18.50", "-12.00", "9.50", "14.25", "22.00"]))
    current_amount = _q(baseline_amount * (Decimal("1.00") + delta_pct / Decimal("100")))
    actual_pct = _q(((current_amount - baseline_amount) / baseline_amount) * Decimal("100"))

    source_data = {
        "invoice_id": invoice_id,
        "currency": "USD",
        "line_items": line_items,
        "tax_rate": format(tax_rate, "f"),
        "discount_amount": format(discount_amount, "f"),
        "baseline_amount": format(baseline_amount, "f"),
        "current_amount": format(current_amount, "f"),
    }
    ai_payload = {
        "cited_invoice_id": invoice_id,
        "cited_skus": skus,
        "subtotal": float(subtotal),
        "tax_amount": float(tax_amount),
        "discount_amount": float(discount_amount),
        "grand_total": float(grand_total),
        "reported_variance_pct": float(actual_pct),
    }
    return source_data, ai_payload


def generate_dataset(output_path: Path, *, seed: int = 2026, per_category: int = 20) -> int:
    rng = random.Random(seed)
    rows: list[dict[str, Any]] = []
    case_idx = 0

    for category in CATEGORIES:
        for _ in range(per_category):
            case_idx += 1
            source_data, payload = _build_base_case(rng, case_idx)
            expected_invariant: str | None = None
            has_violation = True
            output_format = "json"

            if category == "clean_baseline":
                has_violation = False
            elif category == "clean_markdown":
                # Clean Markdown output where all amounts match source exactly,
                # ensuring no false positives on Markdown + INV-009.
                md_lines = [
                    f"Invoice [{source_data['invoice_id']}]",
                    "| SKU | Amount |",
                    "|---|---|",
                ]
                for item in source_data["line_items"]:
                    md_lines.append(f"| {item['sku']} | {item['amount']} |")
                md_lines.extend(
                    [
                        f"- **Subtotal**: ${payload['subtotal']}",
                        f"- **Tax**: ${payload['tax_amount']}",
                        f"- **Discount**: ${payload['discount_amount']}",
                        f"- **Grand Total**: ${payload['grand_total']}",
                        "",
                        f"We owe ${payload['grand_total']}.",
                    ]
                )
                payload = "\n".join(md_lines)
                output_format = "markdown"
                has_violation = False
            elif category == "subtotal_drift":
                drift = Decimal(f"{rng.randint(2, 120)}.{rng.choice(['25', '50', '75'])}")
                new_sub = _q(Decimal(str(payload["subtotal"])) + drift)
                payload["subtotal"] = float(new_sub)
                # Keep grand_total equation internally consistent so only INV-001 catches the lie.
                payload["grand_total"] = float(
                    _q(new_sub + Decimal(str(payload["tax_amount"])) - Decimal(str(payload["discount_amount"])))
                )
                expected_invariant = "INV-001"
            elif category == "tax_discount_error":
                drift = Decimal(f"{rng.randint(5, 80)}.{rng.choice(['10', '50'])}")
                payload["grand_total"] = float(_q(Decimal(str(payload["grand_total"])) + drift))
                expected_invariant = "INV-002"
            elif category == "tax_rate_error":
                # Wrong tax_amount but grand_total kept equation-consistent so
                # only INV-006 (tax vs subtotal*tax_rate) catches the lie.
                wrong_tax = _q(Decimal(str(payload["tax_amount"])) + Decimal(f"{rng.randint(5, 80)}.{rng.choice(['10', '50'])}"))
                payload["tax_amount"] = float(wrong_tax)
                payload["grand_total"] = float(
                    _q(Decimal(str(payload["subtotal"])) + wrong_tax - Decimal(str(payload["discount_amount"])))
                )
                expected_invariant = "INV-006"
            elif category == "discount_error":
                # Wrong discount_amount but grand_total kept equation-consistent so
                # only INV-007 (discount vs source) catches the lie.
                wrong_discount = _q(Decimal(str(payload["discount_amount"])) + Decimal(f"{rng.randint(5, 30)}.{rng.choice(['10', '50'])}"))
                payload["discount_amount"] = float(wrong_discount)
                payload["grand_total"] = float(
                    _q(Decimal(str(payload["subtotal"])) + Decimal(str(payload["tax_amount"])) - wrong_discount)
                )
                expected_invariant = "INV-007"
            elif category == "line_item_error":
                # Wrong amount on one line item but subtotal kept consistent so
                # only INV-008 (per-line match) catches the lie.
                bad_idx = rng.randint(0, len(payload["cited_skus"]) - 1)
                bad_sku = payload["cited_skus"][bad_idx]
                # Find the source line item for this SKU
                source_item = next(
                    (item for item in source_data["line_items"] if item["sku"] == bad_sku),
                    None,
                )
                if source_item is not None:
                    correct_amount = Decimal(source_item["amount"])
                    wrong_amount = _q(correct_amount + Decimal(f"{rng.randint(10, 200)}.{rng.choice(['25', '50', '75'])}"))
                    # Rebuild items list with wrong amount on one item
                    items = list(payload.get("items", []))
                    if not items:
                        items = [
                            {"sku": item["sku"], "amount": float(item["amount"])}
                            for item in source_data["line_items"]
                        ]
                    items[bad_idx] = {"sku": bad_sku, "amount": float(wrong_amount)}
                    payload["items"] = items
                    # Keep subtotal consistent with original (not the wrong items)
                    payload["subtotal"] = float(
                        _q(Decimal(str(payload["subtotal"])) + correct_amount - wrong_amount)
                    )
                    # Recompute grand_total to stay equation-consistent
                    payload["grand_total"] = float(
                        _q(
                            Decimal(str(payload["subtotal"]))
                            + Decimal(str(payload["tax_amount"]))
                            - Decimal(str(payload["discount_amount"]))
                        )
                    )
                    expected_invariant = "INV-008"
            elif category == "prose_amount_error":
                # Markdown output with a wrong standalone prose amount so
                # only INV-009 (prose amounts vs grand total) catches it.
                payload_grand_total = Decimal(str(payload["grand_total"]))
                wrong_prose = _q(payload_grand_total + Decimal(f"{rng.randint(100, 9000)}.{rng.choice(['00', '50'])}"))
                md_lines = [
                    f"Invoice [{source_data['invoice_id']}]",
                    "| SKU | Amount |",
                    "|---|---|",
                ]
                for item in source_data["line_items"]:
                    md_lines.append(f"| {item['sku']} | {item['amount']} |")
                md_lines.extend(
                    [
                        f"- **Subtotal**: ${payload['subtotal']}",
                        f"- **Tax**: ${payload['tax_amount']}",
                        f"- **Discount**: ${payload['discount_amount']}",
                        f"- **Grand Total**: ${payload['grand_total']}",
                        "",
                        f"We owe ${wrong_prose}.",
                    ]
                )
                payload = "\n".join(md_lines)
                output_format = "markdown"
                expected_invariant = "INV-009"
            elif category == "phantom_citation":
                if case_idx % 2 == 0:
                    payload["cited_skus"] = [*payload["cited_skus"], f"SKU-GHOST-{case_idx}"]
                else:
                    payload["cited_invoice_id"] = f"INV-FAKE-{case_idx}"
                expected_invariant = "INV-004"
            elif category == "variance_flip":
                # Flip sign or add large variance drift so percentage accuracy fails clearly.
                actual = Decimal(str(payload["reported_variance_pct"]))
                payload["reported_variance_pct"] = float(-actual if actual != 0 else Decimal("12.50"))
                expected_invariant = "INV-005"
            elif category == "negative_amount":
                payload["discount_amount"] = -float(rng.randint(5, 30))
                payload["grand_total"] = float(
                    _q(
                        Decimal(str(payload["subtotal"]))
                        + Decimal(str(payload["tax_amount"]))
                        - Decimal(str(payload["discount_amount"]))
                    )
                )
                expected_invariant = "INV-003"

            rows.append(
                {
                    "case_id": f"case_{case_idx:03d}",
                    "category": category,
                    "has_violation": has_violation,
                    "expected_invariant": expected_invariant,
                    "source_data": source_data,
                    "ai_output": {"format": output_format, "payload": payload},
                }
            )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":")) + "\n")
    return len(rows)


def main() -> int:
    out = Path(__file__).resolve().parent / "dataset_v1.jsonl"
    count = generate_dataset(out)
    print(f"Generated {count} synthetic cases at {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
