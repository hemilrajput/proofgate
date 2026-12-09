"""Deterministic zero-LLM Markdown claim, table, and citation extractor."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

# Matches standard bullet or bold key-value lines like:
# "- Subtotal: $420.50", "**Grand Total:** USD 1,442.05", "Variance: -12.4%"
KV_LINE_RE = re.compile(
    r"^\s*(?:[-*+]|\d+\.)?\s*(?:\*\*|__)?([A-Za-z][A-Za-z0-9 _/-]{1,60}?)(?:\*\*|__)?\s*:\s*(.+?)\s*$"
)

# Matches explicit [ID:XYZ-123] tags or structured alphanumeric codes like INV-2026-0042, SKU-101.
TAG_ID_RE = re.compile(r"\[ID:([A-Za-z0-9_-]+)\]")
ENTITY_ID_RE = re.compile(r"\b(?:INV|SKU|ORD|CUST|TXN|PROD|REF)-[A-Za-z0-9-]+\b")

# Matches currency/decimal amounts including optional parentheses for negatives: ($20.50) or -$1,240.50
NUMERIC_VALUE_RE = re.compile(
    r"^\s*(?:\*{1,2}|`)?\s*(\(?)([+-]?)\s*(?:[$€£₹]|USD|EUR|GBP|INR)?\s*([+-]?[0-9][0-9,]*(?:\.[0-9]+)?)\s*(%)?(\)?)\s*(?:\*{1,2}|`)?\s*$",
    re.IGNORECASE,
)

KEY_ALIASES: dict[str, str] = {
    "variance": "reported_variance_pct",
    "variance_pct": "reported_variance_pct",
    "reported_variance": "reported_variance_pct",
    "delta_pct": "reported_variance_pct",
}


def _normalize_key(raw_key: str) -> str:
    cleaned = raw_key.strip().strip("*_`").lower()
    normalized = re.sub(r"[\s/-]+", "_", cleaned).strip("_")
    return KEY_ALIASES.get(normalized, normalized)


def _parse_scalar(raw_val: str) -> Any:
    stripped = raw_val.strip().strip("`")
    match = NUMERIC_VALUE_RE.match(stripped)
    if not match:
        return stripped

    open_paren, lead_sign, digits, _pct, close_paren = match.groups()
    is_paren_neg = bool(open_paren and close_paren)
    sign = "-" if (is_paren_neg or lead_sign == "-") else ""
    clean_digits = digits.lstrip("+-").replace(",", "")
    if sign and clean_digits.startswith("-"):
        sign = ""
    return f"{sign}{clean_digits}"


def _is_table_separator(line: str) -> bool:
    stripped = line.strip()
    if "|" not in stripped:
        return False
    cells = [c.strip() for c in stripped.strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells)


def _split_table_row(line: str) -> list[str]:
    return [cell.strip().strip("`") for cell in line.strip().strip("|").split("|")]


@dataclass(frozen=True, slots=True)
class ExtractedMarkdownClaims:
    """Extracted structured claims plus line-level provenance for surgical repair."""

    claims: dict[str, Any]
    source_spans: dict[str, tuple[int, int]] = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)


class MarkdownClaimExtractor:
    """Extracts typed numeric claims, Markdown tables, and entity citations deterministically."""

    @staticmethod
    def extract(markdown_text: str) -> ExtractedMarkdownClaims:
        if not isinstance(markdown_text, str):
            raise ValueError("Markdown ai_output.payload must be a string")

        lines = markdown_text.splitlines()
        claims: dict[str, Any] = {}
        source_spans: dict[str, tuple[int, int]] = {}
        cited_entities: list[str] = []
        seen_entities: set[str] = set()

        def _add_entity(entity: str) -> None:
            if entity and entity not in seen_entities:
                seen_entities.add(entity)
                cited_entities.append(entity)

        idx = 0
        while idx < len(lines):
            line = lines[idx]

            # 1. Extract inline citations from every line (prose, bullets, or tables).
            for tag in TAG_ID_RE.findall(line):
                _add_entity(tag.strip())
            for entity in ENTITY_ID_RE.findall(line):
                _add_entity(entity.strip())

            # 2. Parse Markdown pipe tables when header + separator lines match.
            if (
                "|" in line
                and idx + 1 < len(lines)
                and _is_table_separator(lines[idx + 1])
            ):
                headers = [_normalize_key(h) for h in _split_table_row(line)]
                table_start = idx
                row_idx = idx + 2
                items: list[dict[str, Any]] = []
                while row_idx < len(lines) and "|" in lines[row_idx] and lines[row_idx].strip().startswith("|"):
                    for tag in TAG_ID_RE.findall(lines[row_idx]):
                        _add_entity(tag.strip())
                    for entity in ENTITY_ID_RE.findall(lines[row_idx]):
                        _add_entity(entity.strip())

                    cells = _split_table_row(lines[row_idx])
                    if len(cells) == len(headers):
                        row_dict = {h: _parse_scalar(c) for h, c in zip(headers, cells, strict=True)}
                        item_pos = len(items)
                        items.append(row_dict)
                        source_spans[f"items[{item_pos}]"] = (row_idx, row_idx)
                    row_idx += 1

                if items:
                    existing = claims.get("items", [])
                    claims["items"] = [*existing, *items]
                    source_spans["items"] = (table_start, row_idx - 1)
                idx = row_idx
                continue

            # 3. Parse Key-Value metric lines (clean trailing inline citation tags first).
            clean_line = TAG_ID_RE.sub("", line)
            kv_match = KV_LINE_RE.match(clean_line)
            if kv_match:
                raw_key, raw_val = kv_match.groups()
                key = _normalize_key(raw_key)
                # Preserve original normalized key too if an alias mapped to reported_variance_pct
                parsed_val = _parse_scalar(raw_val)
                if key:
                    claims[key] = parsed_val
                    source_spans[key] = (idx, idx)

            idx += 1

        if cited_entities:
            claims["cited_entities"] = cited_entities

        return ExtractedMarkdownClaims(claims=claims, source_spans=source_spans, lines=lines)
