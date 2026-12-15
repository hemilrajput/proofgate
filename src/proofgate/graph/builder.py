"""Canonical serialization and Ground-Truth Fact Graph construction."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

ID_FIELD_NAMES = frozenset(
    {
        "id",
        "invoice_id",
        "order_id",
        "sku",
        "product_id",
        "customer_id",
        "vendor_id",
        "account_id",
        "entity_id",
        "reference_id",
        "transaction_id",
    }
)


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def canonical_json(data: Any) -> str:
    """Serialize arbitrary JSON-compatible data deterministically."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default)


def sha256_hex(content: str) -> str:
    """Return lowercase SHA-256 hex digest for UTF-8 content."""
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _within_magnitude(d: Decimal) -> bool:
    return not d.is_finite() or abs(d) <= MAX_NUMERIC_MAGNITUDE


def to_decimal(value: Any) -> Decimal | Any:
    """Convert numeric values and numeric strings to exact Decimal when unambiguous.

    Exponent notation (4.205E+2) and values above MAX_NUMERIC_MAGNITUDE are
    rejected so LLM-controlled text can never raise decimal.Overflow later.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        return value if _within_magnitude(value) else value
    if isinstance(value, int):
        d = Decimal(value)
        return d if _within_magnitude(d) else value
    if isinstance(value, float):
        d = Decimal(str(value))
        return d if _within_magnitude(d) else value
    if isinstance(value, str):
        stripped = value.strip()
        if stripped and _looks_numeric(stripped) and not _EXPONENT_NOTATION_RE.search(stripped):
            try:
                d = Decimal(stripped)
                return d if _within_magnitude(d) else value
            except InvalidOperation:
                return value
        # Comma-grouped thousands ("1,234.56") are numeric, not text.
        if stripped and _THOUSANDS_RE.match(stripped):
            try:
                d = Decimal(stripped.replace(",", ""))
                return d if _within_magnitude(d) else value
            except InvalidOperation:
                return value
    return value


_THOUSANDS_RE = re.compile(r"^[+-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?$")

# Upper bound for any numeric value a policy expression may operate on;
# LLM-controlled exponent strings (9.9E+999999) must not reach Decimal math.
MAX_NUMERIC_MAGNITUDE = Decimal("1e18")

_EXPONENT_NOTATION_RE = re.compile(r"[eE][+-]?\d")


def _looks_numeric(text: str) -> bool:
    candidate = text[1:] if text[0] in ("+", "-") else text
    if not candidate:
        return False
    return candidate.replace(".", "", 1).isdigit() and candidate.count(".") <= 1


def _normalize_value(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _normalize_value(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_normalize_value(item) for item in value]
    return to_decimal(value)


def _extract_entity_ids(node: Any, sink: set[str]) -> None:
    if isinstance(node, dict):
        for key, val in node.items():
            if key.lower() in ID_FIELD_NAMES and isinstance(val, str) and val.strip():
                sink.add(val.strip())
            elif isinstance(val, (dict, list)):
                _extract_entity_ids(val, sink)
    elif isinstance(node, list):
        for item in node:
            _extract_entity_ids(item, sink)


@dataclass(frozen=True, slots=True)
class FactGraph:
    """Immutable ground-truth facts extracted from raw source records."""

    source_hash: str
    raw_source: dict[str, Any]
    normalized_source: dict[str, Any]
    line_items: list[dict[str, Any]] = field(default_factory=list)
    entity_ids: frozenset[str] = field(default_factory=frozenset)


class FactGraphBuilder:
    """Builds a deterministic FactGraph from raw JSON/DB payloads."""

    @staticmethod
    def build(source_data: dict[str, Any]) -> FactGraph:
        if not isinstance(source_data, dict):
            raise ValueError("source_data must be a JSON object/dict")

        source_hash = sha256_hex(canonical_json(source_data))
        normalized = _normalize_value(source_data)

        raw_items = normalized.get("line_items")
        line_items = [item for item in raw_items if isinstance(item, dict)] if isinstance(raw_items, list) else []

        ids: set[str] = set()
        _extract_entity_ids(source_data, ids)

        return FactGraph(
            source_hash=source_hash,
            raw_source=source_data,
            normalized_source=normalized,
            line_items=line_items,
            entity_ids=frozenset(ids),
        )
