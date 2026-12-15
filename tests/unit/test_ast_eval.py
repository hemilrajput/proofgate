"""Unit and security tests for SafeASTEvaluator."""

from __future__ import annotations

import pytest

from proofgate.errors import PolicySecurityError, PolicySyntaxError, VerificationEvaluationError
from proofgate.verifier.ast_eval import MAX_EXPR_LENGTH, SafeASTEvaluator


def _sample_context() -> dict:
    return {
        "claim": {"subtotal": 0.3, "a": 0.1, "b": 0.2, "tax": "10.50", "_secret": "hidden"},
        "source": {"discount": "5.00"},
        "line_items": [{"amount": "100.25", "qty": 2}, {"amount": "49.75", "qty": 1}],
        "meta": {"request_id": "req_1"},
    }


def test_decimal_precision_avoids_float_drift() -> None:
    assert SafeASTEvaluator.evaluate("claim.a + claim.b == claim.subtotal", _sample_context()) is True


def test_collection_projection_and_sum() -> None:
    ctx = _sample_context()
    assert SafeASTEvaluator.evaluate("sum(line_items.amount) == 150.00", ctx) is True
    assert SafeASTEvaluator.evaluate("min(line_items.qty) >= 1 and len(line_items) == 2", ctx) is True


@pytest.mark.parametrize(
    "malicious_expr",
    [
        "__import__('os').system('echo pwned')",
        "claim.__class__.__mro__",
        "(lambda x: x)(1)",
        "9 ** 9 ** 9",
        "eval('1 + 1')",
        "open('secret.txt')",
        "claim._secret == 'hidden'",
        "unknown_var + 1",
        "claim.subtotal.as_tuple()",
        "[x for x in line_items]",
    ],
)
def test_blocks_ast_injection_and_unsafe_nodes(malicious_expr: str) -> None:
    with pytest.raises(PolicySecurityError):
        SafeASTEvaluator.evaluate(malicious_expr, _sample_context())


def test_blocks_excessive_length_and_depth() -> None:
    long_expr = "1 + " * 150 + "1"
    assert len(long_expr) > MAX_EXPR_LENGTH
    with pytest.raises(PolicySecurityError):
        SafeASTEvaluator.compile(long_expr)

    deep_expr = "abs(" * 22 + "1" + ")" * 22
    with pytest.raises(PolicySecurityError):
        SafeASTEvaluator.compile(deep_expr)


def test_rejects_invalid_syntax() -> None:
    with pytest.raises(PolicySyntaxError):
        SafeASTEvaluator.compile("claim.subtotal + ")


def test_reports_division_by_zero_and_missing_fields() -> None:
    with pytest.raises(VerificationEvaluationError):
        SafeASTEvaluator.evaluate("10 / 0 == 1", _sample_context())

    with pytest.raises(VerificationEvaluationError):
        SafeASTEvaluator.evaluate("claim.nonexistent >= 0", _sample_context())


def test_within_helper_function():
    ctx = {"claim": {"grand_total": "110.01", "subtotal": "100.00", "tax_amount": "10.00"}}
    assert SafeASTEvaluator.evaluate("within(claim.grand_total, claim.subtotal + claim.tax_amount, 0.01)", ctx) is True
    assert SafeASTEvaluator.evaluate("within(claim.grand_total, claim.subtotal + claim.tax_amount, 0.005)", ctx) is False


def test_within_handles_none_without_crashing():
    """within() returns False for None values instead of raising InvalidOperation."""
    ctx = {"claim": {"amount": None}}
    assert SafeASTEvaluator.evaluate("within(claim.amount, 100, 0.01)", ctx) is False


def test_all_within_handles_none_without_crashing():
    """all_within() returns False for None values instead of raising InvalidOperation."""
    ctx = {"claim": {"amounts": [None, "not_a_number"]}}
    assert SafeASTEvaluator.evaluate("all_within(claim.amounts, 100, 0.01)", ctx) is False


def test_decimal_overflow_and_giant_exponents_fail_safely() -> None:
    """Giant LLM exponent strings (9.9E+999999) do not crash the engine with DecimalOverflow."""
    ctx = {"claim": {"subtotal": "9.9E+999999"}}
    with pytest.raises(VerificationEvaluationError):
        SafeASTEvaluator.evaluate("claim.subtotal >= 0", ctx)
