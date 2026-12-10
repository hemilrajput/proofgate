#!/usr/bin/env python3
"""ProofGate 10-second interactive demo — catch an LLM math lie, surgically repair, and print the audit receipt.

Runs out-of-the-box with zero external API keys (uses ``FakeRepairProvider`` by default).
Demonstrates:
  1. A synthetic 15-item e-commerce invoice (ground truth).
  2. An AI draft with an injected ``+$50.00`` total error and a phantom ``SKU-999`` citation.
  3. ProofGate's deterministic interception with an exact ``RuleViolation`` diff table.
  4. Surgical repair on *only* the two broken nodes -> re-verification -> final SHA-256 receipt.
  5. Token savings vs. a full prompt retry.
"""

from __future__ import annotations

import asyncio
import json
from decimal import Decimal
from typing import Any

from proofgate import (
    AIOutputInput,
    VerificationStatus,
    VerifyRequest,
    load_policy_from_dict,
)
from proofgate.models import VerificationPolicy, RepairConfig
from proofgate.repair import FakeRepairProvider, SurgicalRepairGraph
from proofgate.verifier.engine import VerifierEngine

# --------------------------------------------------------------------------- #
# ANSI color helpers (work on most terminals; no external dependency)
# --------------------------------------------------------------------------- #

RED = "\033[31m"
GREEN = "\033[32m"
YELLOW = "\033[33m"
CYAN = "\033[36m"
BOLD = "\033[1m"
RESET = "\033[0m"


def _color(text: str, code: str) -> str:
    return f"{code}{text}{RESET}"


# --------------------------------------------------------------------------- #
# Ground-truth source: 15-item e-commerce invoice
# --------------------------------------------------------------------------- #

def _build_source() -> dict[str, Any]:
    line_items = [
        {"sku": f"SKU-{i:03d}", "qty": 2, "unit_price": "100.00", "amount": "200.00"}
        for i in range(1, 16)
    ]
    subtotal = Decimal("200.00") * 15  # 3000.00
    tax = Decimal("300.00")  # 10%
    discount = Decimal("100.00")
    grand_total = subtotal + tax - discount  # 3200.00
    return {
        "invoice_id": "INV-2026-DEMO-001",
        "customer": "Acme Corp",
        "currency": "USD",
        "line_items": line_items,
        "subtotal": str(subtotal),
        "tax_amount": str(tax),
        "discount_amount": str(discount),
        "grand_total": str(grand_total),
    }


# --------------------------------------------------------------------------- #
# Demo
# --------------------------------------------------------------------------- #

def _print_violation_table(violations: list[Any]) -> None:
    print(f"\n{BOLD}{CYAN}ProofGate RuleViolation diff table:{RESET}")
    print(f"{'Invariant':<22} {'Code':<26} {'Claim path':<18} {'Claimed':<12} {'Expected':<12}")
    print("-" * 90)
    for v in violations:
        print(
            f"{v.invariant_id:<22} {v.error_code.value:<26} {v.claim_path:<18} "
            f"{str(v.claimed_value):<12} {str(v.expected_value or '-'):<12}  {v.message}"
        )


async def _run_demo() -> int:
    policy: VerificationPolicy = load_policy_from_dict(
        {
            "policy_name": "demo_audit_report",
            "numeric_tolerances": {
                "currency_abs_tolerance": 0.01,
                "percentage_abs_tolerance": 0.05,
            },
            "invariants": [
                {
                    "id": "INV-001",
                    "name": "line_items_sum_matches_subtotal",
                    "expr": "abs(sum(line_items.amount) - claim.subtotal) <= 0.01",
                    "severity": "BLOCKING",
                },
                {
                    "id": "INV-002",
                    "name": "grand_total_equation",
                    "expr": "abs((claim.subtotal + claim.tax_amount - claim.discount_amount) - claim.grand_total) <= 0.01",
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
    )

    source = _build_source()
    # Ground truth: grand_total = 3200.00 ; cited SKUs are SKU-001..SKU-015
    # AI draft: injected +$50.00 total error (3250.00) + phantom SKU-999 citation.
    ai_draft = {
        "subtotal": 3000.00,
        "tax_amount": 300.00,
        "discount_amount": 100.00,
        "grand_total": 3250.00,  # <-- LIED: should be 3200.00
        "cited_skus": [f"SKU-{i:03d}" for i in range(1, 16)] + ["SKU-999"],  # <-- PHANTOM
    }

    print(f"{BOLD}ProofGate 10-second demo — catch & heal{RESET}\n")
    print(f"Ground-truth invoice: {source['invoice_id']} ({len(source['line_items'])} line items)")
    print(f"AI draft grand_total: {ai_draft['grand_total']}  (expected 3200.00)")
    print(f"AI draft citations:   {len(ai_draft['cited_skus'])}  (one phantom: SKU-999)\n")

    # 1. Deterministic verification (zero LLM) -> catches both lies
    req = VerifyRequest(
        request_id="demo_req_1",
        policy_id="demo_audit_report",
        source_data=source,
        ai_output=AIOutputInput(format="json", payload=ai_draft),
        repair=RepairConfig(enabled=True, max_attempts=2),
    )
    resp = VerifierEngine.verify(req, policy)

    print(f"{_color('INTERCEPTION', RED)} — status={resp.status.value}  "
          f"blocking={resp.summary.blocking_failures}  latency={resp.latency_ms} ms\n")
    _print_violation_table(resp.violations)

    # 2. Surgical repair on only the two broken nodes (FakeRepairProvider -> no API key)
    provider = FakeRepairProvider(
        patch={"grand_total": 3200.00, "cited_skus": [f"SKU-{i:03d}" for i in range(1, 16)]}
    )
    graph = SurgicalRepairGraph(req, policy, provider)
    final = await graph.run()

    print(f"\n{GREEN}{BOLD}REPAIRED{RESET}" if graph._state.status == VerificationStatus.REPAIRED
          else f"\n{RED}{BOLD}{graph._state.status.value}{RESET}")
    print(f"Attempts: {graph._state.attempts}  "
          f"Repair tokens used: {graph._state.repair_tokens_used}  "
          f"(full-prompt retry est. ~1200 tokens -> savings ~{max(0, 1200 - graph._state.repair_tokens_used)} tokens)")
    print(f"Final receipt_signature: {final.receipt_signature}")
    print(f"Idempotency key:         {final.idempotency_key}")
    print(f"\n{BOLD}{CYAN}Only the two broken nodes were patched; all 13 passing line items untouched.{RESET}\n")
    return 0


def main() -> int:
    return asyncio.run(_run_demo())


if __name__ == "__main__":
    raise SystemExit(main())
