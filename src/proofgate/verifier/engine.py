"""Zero-LLM deterministic verification engine."""

from __future__ import annotations

import ast
import re
import time
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from proofgate.errors import (
    MissingFieldError,
    PolicySecurityError,
    PolicySyntaxError,
    VerificationEvaluationError,
)
from proofgate.extractor.markdown import MarkdownClaimExtractor
from proofgate.graph.builder import (
    FactGraph,
    FactGraphBuilder,
    canonical_json,
    sha256_hex,
    to_decimal,
)
from proofgate.models import (
    CheckType,
    ErrorCode,
    ExtractionCoverage,
    InvariantRule,
    RuleViolation,
    Severity,
    VerificationPolicy,
    VerificationStatus,
    VerificationSummary,
    VerifyRequest,
    VerifyResponse,
)
from proofgate.verifier.ast_eval import SafeASTEvaluator


def _extract_claims(request: VerifyRequest) -> dict[str, Any]:
    if request.ai_output.format == "json":
        if not isinstance(request.ai_output.payload, dict):
            raise ValueError("JSON ai_output.payload must be a dictionary")
        return request.ai_output.payload
    if request.ai_output.format == "markdown":
        if not isinstance(request.ai_output.payload, str):
            raise ValueError("Markdown ai_output.payload must be a string")
        return MarkdownClaimExtractor().extract(request.ai_output.payload).claims
    raise ValueError(f"Unsupported ai_output format: {request.ai_output.format}")


def _extract_citations(claims: dict[str, Any], target_fields: list[str] | None) -> list[tuple[str, str]]:
    fields = list(target_fields) if target_fields is not None else [k for k in claims if k.startswith("cited_")]
    if "cited_entities" in claims and "cited_entities" not in fields:
        fields.append("cited_entities")
    refs: list[tuple[str, str]] = []
    for field_name in fields:
        if field_name not in claims:
            continue
        val = claims[field_name]
        if isinstance(val, str) and val.strip():
            refs.append((f"$.{field_name}", val.strip()))
        elif isinstance(val, list):
            for idx, item in enumerate(val):
                if isinstance(item, str) and item.strip():
                    refs.append((f"$.{field_name}[{idx}]", item.strip()))
    return refs


def _infer_claim_path(expr: str) -> str:
    tree = ast.parse(expr, mode="eval")
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "claim"
        ):
            return f"$.{node.attr}"
    return "$"


AMOUNT_KEYS = ("amount", "line total", "total", "price")
UNIT_PRICE_KEYS = ("unit price", "price per unit", "unit cost", "unit amount")
QUANTITY_KEYS = ("qty", "quantity")


def _find_dict_key(
    row: dict[str, Any],
    candidates: tuple[str, ...],
    *,
    exclude: tuple[str, ...] = (),
) -> str | None:
    """Find the row key matching the highest-priority candidate.

    Exact matches beat substring matches, and candidate order beats column
    order, so the result never depends on how a table happens to be laid out.
    """
    # Underscore-prefixed keys are extractor provenance, not claimed columns.
    normalized = {
        " ".join(key.lower().replace("_", " ").split()): key
        for key in row
        if not key.startswith("_")
    }
    names = [name for name in normalized if not any(term in name for term in exclude)]
    for candidate in candidates:
        if candidate in names:
            return normalized[candidate]
    for candidate in candidates:
        for name in names:
            if candidate in name:
                return normalized[name]
    return None


def _find_amount_key(row: dict[str, Any]) -> str | None:
    """Locate the line-total column, never a per-unit price."""
    return _find_dict_key(row, AMOUNT_KEYS, exclude=("unit",))


def _numeric_field(row: dict[str, Any], key: str | None) -> Decimal | None:
    value = to_decimal(row[key]) if key else None
    return value if isinstance(value, Decimal) and value.is_finite() else None


def _source_line_amount(row: dict[str, Any]) -> Decimal | None:
    """Return the source line total, derived from quantity x unit price if absent."""
    amount_key = _find_amount_key(row)
    if amount_key:
        return _numeric_field(row, amount_key)
    unit_price = _numeric_field(row, _find_dict_key(row, UNIT_PRICE_KEYS))
    quantity = _numeric_field(row, _find_dict_key(row, QUANTITY_KEYS))
    return None if unit_price is None or quantity is None else unit_price * quantity


class VerifierEngine:
    """Stateless, zero-LLM deterministic AI output verifier."""

    @staticmethod
    def verify(request: VerifyRequest, policy: VerificationPolicy) -> VerifyResponse:
        start_ns = time.perf_counter_ns()
        fact_graph = FactGraphBuilder.build(request.source_data)
        claims = _extract_claims(request)
        output_hash = sha256_hex(canonical_json(request.ai_output.payload))
        policy_hash = policy.policy_hash or sha256_hex(
            canonical_json(policy.model_dump(exclude={"policy_hash"}, mode="json"))
        )

        context = {
            "claim": claims,
            "source": fact_graph.normalized_source,
            "line_items": fact_graph.line_items,
            "claim_items": claims.get("items", []),
            "meta": {"request_id": request.request_id, "policy_id": request.policy_id},
        }

        violations: list[RuleViolation] = []
        rules_checked = 0

        # Only the Markdown extractor emits conflict markers; a JSON payload may
        # legitimately contain a field whose name ends in "_conflict".
        for key, values in claims.items():
            if request.ai_output.format == "markdown" and key.endswith("_conflict"):
                metric_name = key[: -len("_conflict")]
                violations.append(
                    RuleViolation(
                        invariant_id=f"CONFLICT-{metric_name.upper()}",
                        severity=Severity.BLOCKING,
                        error_code=ErrorCode.CONFLICTING_CLAIM,
                        claim_path=f"$.{metric_name}",
                        claimed_value=str(values),
                        message=f"Conflicting duplicate claims for '{metric_name}': {values}",
                    )
                )

        for rule in policy.invariants:
            try:
                rule_violations, checked = VerifierEngine._evaluate_rule(rule, context, fact_graph, policy)
            except (PolicySyntaxError, PolicySecurityError):
                raise
            except Exception as exc:
                # AI-controlled values must never crash a run: an unevaluable
                # rule fails closed, and the remaining rules still execute.
                checked = True
                rule_violations = [
                    RuleViolation(
                        invariant_id=rule.id,
                        severity=Severity.BLOCKING,
                        error_code=ErrorCode.INVARIANT_MISMATCH,
                        claim_path=_infer_claim_path(rule.expr) if rule.expr else "$",
                        message=f"Invariant could not be evaluated ({type(exc).__name__})",
                    )
                ]
            if checked:
                rules_checked += 1
            violations.extend(rule_violations)

        blocking_failures = sum(1 for v in violations if v.severity == Severity.BLOCKING)
        warning_count = sum(1 for v in violations if v.severity == Severity.WARNING)
        failed_rule_ids = {v.invariant_id for v in violations}
        passed = max(0, rules_checked - len(failed_rule_ids))

        status = VerificationStatus.PASS if blocking_failures == 0 else VerificationStatus.FAIL
        idempotency_key = sha256_hex(f"{fact_graph.source_hash}:{output_hash}:{policy_hash}")
        verified_at = datetime.now(UTC)
        receipt_payload = canonical_json([v.model_dump(mode="json") for v in violations])
        receipt_signature = sha256_hex(
            f"{idempotency_key}:{status.value}:{receipt_payload}:{verified_at.isoformat()}"
        )
        latency_ms = round((time.perf_counter_ns() - start_ns) / 1_000_000, 3)
        coverage = VerifierEngine._compute_coverage(request, claims)

        return VerifyResponse(
            status=status,
            idempotency_key=idempotency_key,
            source_hash=fact_graph.source_hash,
            output_hash=output_hash,
            policy_hash=policy_hash,
            receipt_signature=receipt_signature,
            summary=VerificationSummary(
                total_rules_checked=rules_checked,
                passed=passed,
                warnings=warning_count,
                blocking_failures=blocking_failures,
            ),
            violations=violations,
            coverage=coverage,
            latency_ms=latency_ms,
            verified_at=verified_at,
        )

    @staticmethod
    def _compute_coverage(
        request: VerifyRequest, claim_payload: dict[str, Any]
    ) -> ExtractionCoverage:
        if request.ai_output.format == "json":
            count = len(claim_payload)
            return ExtractionCoverage(
                extracted_claims=count,
                total_numeric_tokens=count,
                coverage_ratio=1.0,
            )
        raw = request.ai_output.payload if isinstance(request.ai_output.payload, str) else ""
        # Count standalone numeric tokens only: strip entity IDs (INV-2026-1001)
        # and ISO dates (2026-12-10) first, since they are identifiers, not claims.
        cleaned = re.sub(r"\b[A-Za-z]{2,}[-_][A-Za-z0-9-]+", " ", raw)
        cleaned = re.sub(r"\b\d{4}-\d{1,2}-\d{1,2}\b", " ", cleaned)
        total_tokens = len(re.findall(r"\b\d[\d.,]*\b", cleaned))
        extracted = len(claim_payload)
        ratio = 1.0 if total_tokens == 0 else round(min(1.0, extracted / total_tokens), 4)
        return ExtractionCoverage(
            extracted_claims=extracted,
            total_numeric_tokens=total_tokens,
            coverage_ratio=ratio,
        )

    @staticmethod
    def _evaluate_rule(
        rule: InvariantRule,
        context: dict[str, Any],
        fact_graph: FactGraph,
        policy: VerificationPolicy,
    ) -> tuple[list[RuleViolation], bool]:
        if rule.check_type == CheckType.AST_EXPR:
            assert rule.expr is not None
            try:
                ok = bool(SafeASTEvaluator.evaluate(rule.expr, context))
            except MissingFieldError as exc:
                if rule.when_present:
                    return [], False
                return [
                    RuleViolation(
                        invariant_id=rule.id,
                        severity=rule.severity,
                        error_code=ErrorCode.MISSING_CLAIM_FIELD,
                        claim_path=_infer_claim_path(rule.expr),
                        message=str(exc),
                    )
                ], True
            except VerificationEvaluationError as exc:
                return [
                    RuleViolation(
                        invariant_id=rule.id,
                        severity=rule.severity,
                        error_code=ErrorCode.INVARIANT_MISMATCH,
                        claim_path=_infer_claim_path(rule.expr),
                        message=str(exc),
                    )
                ], True

            if ok:
                return [], True
            return [
                RuleViolation(
                    invariant_id=rule.id,
                    severity=rule.severity,
                    error_code=ErrorCode.INVARIANT_MISMATCH,
                    claim_path=_infer_claim_path(rule.expr),
                    message=rule.description or f"Invariant '{rule.name}' evaluated to False",
                )
            ], True

        if rule.check_type == CheckType.GROUNDING_REF:
            refs = _extract_citations(context["claim"], rule.target_fields)
            violations = [
                RuleViolation(
                    invariant_id=rule.id,
                    severity=rule.severity,
                    error_code=ErrorCode.PHANTOM_CITATION,
                    claim_path=path,
                    claimed_value=entity_id,
                    message=f"Phantom citation '{entity_id}' does not exist in ground-truth FactGraph",
                )
                for path, entity_id in refs
                if entity_id not in fact_graph.entity_ids
            ]
            return violations, True

        if rule.check_type == CheckType.VARIANCE_CHECK:
            base_key = rule.baseline_field or "baseline_amount"
            curr_key = rule.current_field or "current_amount"
            pct_key = rule.claimed_pct_field or "reported_variance_pct"

            src = fact_graph.normalized_source
            clm = context["claim"]
            missing = base_key not in src or curr_key not in src or pct_key not in clm
            if missing:
                if rule.when_present:
                    return [], False
                return [
                    RuleViolation(
                        invariant_id=rule.id,
                        severity=rule.severity,
                        error_code=ErrorCode.MISSING_CLAIM_FIELD,
                        claim_path=f"$.{pct_key}",
                        message=f"Missing variance fields ({base_key}, {curr_key}, or {pct_key})",
                    )
                ], True

            baseline = to_decimal(src[base_key])
            current = to_decimal(src[curr_key])
            claimed_pct = to_decimal(clm[pct_key])
            if not all(isinstance(v, Decimal) for v in (baseline, current, claimed_pct)):
                return [
                    RuleViolation(
                        invariant_id=rule.id,
                        severity=rule.severity,
                        error_code=ErrorCode.VARIANCE_DRIFT,
                        claim_path=f"$.{pct_key}",
                        claimed_value=str(clm[pct_key]),
                        message="Variance check inputs must be numeric",
                    )
                ], True

            if baseline == Decimal("0"):
                return [
                    RuleViolation(
                        invariant_id=rule.id,
                        severity=rule.severity,
                        error_code=ErrorCode.VARIANCE_DRIFT,
                        claim_path=f"$.{pct_key}",
                        claimed_value=format(claimed_pct, "f"),
                        message="Baseline amount is zero; percentage variance undefined",
                    )
                ], True

            expected_pct = ((current - baseline) / baseline) * Decimal("100")
            tol = Decimal(str(rule.tolerance if rule.tolerance is not None else policy.numeric_tolerances.percentage_abs_tolerance))
            delta = abs(claimed_pct - expected_pct)
            if delta > tol:
                return [
                    RuleViolation(
                        invariant_id=rule.id,
                        severity=rule.severity,
                        error_code=ErrorCode.VARIANCE_DRIFT,
                        claim_path=f"$.{pct_key}",
                        claimed_value=format(claimed_pct, "f"),
                        expected_value=f"{expected_pct:.4f}",
                        delta=f"{delta:.4f}",
                        message=f"Variance drift: expected {expected_pct:.2f}%, got {claimed_pct}%",
                    )
                ], True
            return [], True

        if rule.check_type == CheckType.LINE_ITEM_MATCH:
            claim_items = context.get("claim_items") or []
            source_items = fact_graph.line_items
            tol = Decimal(
                str(rule.tolerance if rule.tolerance is not None else policy.numeric_tolerances.currency_abs_tolerance)
            )

            violations: list[RuleViolation] = []
            matched_source_skus: set[str] = set()

            for idx, claim_item in enumerate(claim_items):
                if not isinstance(claim_item, dict):
                    continue
                sku_key = _find_dict_key(claim_item, ("sku",))
                amount_key = _find_amount_key(claim_item)
                compares_unit_price = amount_key is None
                if compares_unit_price:
                    amount_key = _find_dict_key(claim_item, UNIT_PRICE_KEYS)
                if not sku_key or not amount_key:
                    continue
                claim_sku = str(claim_item[sku_key]).strip()
                claim_amount = _numeric_field(claim_item, amount_key)

                # Find matching source item by SKU (case-insensitive).
                source_item = None
                for item in source_items:
                    if not isinstance(item, dict):
                        continue
                    item_sku_key = _find_dict_key(item, ("sku",))
                    if item_sku_key and str(item[item_sku_key]).strip().lower() == claim_sku.lower():
                        source_item = item
                        break

                if source_item is None:
                    violations.append(
                        RuleViolation(
                            invariant_id=rule.id,
                            severity=rule.severity,
                            error_code=ErrorCode.PHANTOM_CITATION,
                            claim_path=f"$.items[{idx}].{sku_key}",
                            claimed_value=claim_sku,
                            message=f"Phantom line item '{claim_sku}' not found in ground-truth source",
                        )
                    )
                    continue

                matched_source_skus.add(claim_sku.lower())

                if compares_unit_price:
                    source_amount = _numeric_field(
                        source_item, _find_dict_key(source_item, UNIT_PRICE_KEYS)
                    )
                else:
                    source_amount = _source_line_amount(source_item)
                if source_amount is None:
                    continue

                if claim_amount is None:
                    violations.append(
                        RuleViolation(
                            invariant_id=rule.id,
                            severity=rule.severity,
                            error_code=ErrorCode.INVARIANT_MISMATCH,
                            claim_path=f"$.items[{idx}].{amount_key}",
                            claimed_value=str(claim_item[amount_key]),
                            expected_value=format(source_amount, "f"),
                            message=f"Line item '{claim_sku}' amount is not a valid number",
                        )
                    )
                    continue

                if abs(claim_amount - source_amount) > tol:
                    violations.append(
                        RuleViolation(
                            invariant_id=rule.id,
                            severity=rule.severity,
                            error_code=ErrorCode.INVARIANT_MISMATCH,
                            claim_path=f"$.items[{idx}].{amount_key}",
                            claimed_value=format(claim_amount, "f"),
                            expected_value=format(source_amount, "f"),
                            delta=format(abs(claim_amount - source_amount), "f"),
                            message=(
                                f"Line item '{claim_sku}' amount {claim_amount} "
                                f"does not match source amount {source_amount}"
                            ),
                        )
                    )

            # Source→claim: only when the claim provides line items, source
            # items with no matching claim line item are missing.
            if claim_items:
                for idx, source_item in enumerate(source_items):
                    if not isinstance(source_item, dict):
                        continue
                    source_sku_key = _find_dict_key(source_item, ("sku",))
                    if not source_sku_key:
                        continue
                    source_sku = str(source_item[source_sku_key]).strip()
                    if source_sku.lower() in matched_source_skus:
                        continue
                    source_amount = _source_line_amount(source_item)
                    if source_amount is None:
                        continue
                    violations.append(
                        RuleViolation(
                            invariant_id=rule.id,
                            severity=rule.severity,
                            error_code=ErrorCode.MISSING_CLAIM_FIELD,
                            claim_path=f"$.items[{idx}].{source_sku_key}",
                            claimed_value=None,
                            expected_value=format(source_amount, "f"),
                            delta=None,
                            message=(
                                f"Source line item '{source_sku}' is missing from the claim output "
                                f"(expected amount {source_amount})."
                            ),
                        )
                    )

            return violations, True

        return [], False


def verify(request: VerifyRequest, policy: VerificationPolicy) -> VerifyResponse:
    """Convenience functional entry point for zero-LLM deterministic verification."""
    return VerifierEngine.verify(request, policy)
