"""Deterministic Markdown claim extractor (zero LLM calls).

Parses semi-structured Markdown audit reports into structured claims plus
line-span provenance, so surgical repair knows exactly which lines to patch
without touching valid passing prose. Never calls an LLM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar


@dataclass(frozen=True, slots=True)
class ExtractedMarkdownClaims:
    """Structured claims pulled from Markdown plus line-span provenance."""

    claims: dict[str, Any]
    source_spans: dict[str, tuple[int, int]]


class MarkdownClaimExtractor:
    """Parse Markdown audit reports into structured claims without an LLM."""

    # Human-readable Markdown label -> canonical claim key.
    # Order matters: longer/more-specific labels first so "grand total"
    # wins over "total" and "tax amount" wins over "tax".
    _LABEL_MAP: ClassVar[dict[str, str]] = {
        "grand total": "grand_total",
        "discount amount": "discount_amount",
        "tax amount": "tax_amount",
        "subtotal": "subtotal",
        "tax": "tax_amount",
        "discount": "discount_amount",
        "reported variance pct": "reported_variance_pct",
        "variance pct": "reported_variance_pct",
        "reported variance": "reported_variance_pct",
    }

    # Currency symbols and ISO codes to strip before numeric conversion.
    _CURRENCY_SYMBOLS = re.compile(r"[\$€£₹]\s*")
    _ISO_CURRENCY = re.compile(r"\b(USD|EUR|GBP|INR)\s*", re.IGNORECASE)
    _COMMAS = re.compile(r",")

    # Line-level patterns.
    _KV_LINE = re.compile(r"^(?:\s*[-*•]?\s*)(.*?):\s*(.*?)\s*$")
    _TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
    _SEPARATOR_ROW = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")

    # Citation / entity patterns.
    _BRACKET_CITATION = re.compile(r"\[ID:([A-Za-z0-9_-]+)\]")
    _BACKTICK_CITATION = re.compile(r"`([A-Za-z0-9_-]+)`")
    _ENTITY_ID = re.compile(
        r"\b(INV|SKU|CUST|ORD|TXN|ACC|REF)[-_][A-Za-z0-9]+\b"
    )

    # Percent variance: +15.2% / -12.4%.
    _PERCENT = re.compile(r"([+-]?\d+(?:\.\d+)?)\s*%")

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def extract(self, text: str) -> ExtractedMarkdownClaims:
        """Extract deterministic claims and line spans from Markdown text."""
        claims: dict[str, Any] = {}
        spans: dict[str, tuple[int, int]] = {}

        lines = text.split("\n")

        # 1. Line-by-line: key/value metrics and Markdown tables.
        self._scan_lines(lines, claims, spans)

        # 2. Whole-text: inline citations (bracket / backtick / entity ID).
        cited = self._extract_citations(text)
        if cited:
            claims["cited_entities"] = cited
            spans["$.cited_entities"] = (1, len(lines))

        return ExtractedMarkdownClaims(claims=claims, source_spans=spans)

    # ------------------------------------------------------------------ #
    # Line scanning
    # ------------------------------------------------------------------ #

    def _scan_lines(
        self,
        lines: list[str],
        claims: dict[str, Any],
        spans: dict[str, tuple[int, int]],
    ) -> None:
        idx = 0
        while idx < len(lines):
            line = lines[idx]
            stripped = line.strip()

            # Markdown table block: header -> separator -> data rows.
            if self._TABLE_ROW.match(stripped):
                table_start = idx + 1  # 1-based line number of header
                rows, next_idx = self._consume_table(lines, idx)
                if rows:
                    claims["items"] = rows
                    spans["$.items"] = (table_start, next_idx)
                idx = max(idx + 1, next_idx)
                continue

            # Key/Value metric line: "- Subtotal: $420.50"
            kv = self._KV_LINE.match(stripped)
            if kv:
                raw_label, raw_value = kv.group(1), kv.group(2)
                label = self._normalize_label(raw_label)
                if label:
                    parsed = self._parse_value(raw_value)
                    # Percent-looking variance values get their own key.
                    if label == "reported_variance_pct" and isinstance(
                        parsed, (int, float, Decimal, str)
                    ):
                        claims[label] = self._to_decimal(parsed)
                    else:
                        claims[label] = parsed
                    spans[f"$.{label}"] = (idx + 1, idx + 1)
            idx += 1

    def _consume_table(
        self, lines: list[str], start_idx: int
    ) -> tuple[list[dict[str, Any]], int]:
        """Consume a Markdown table block starting at a header row."""
        header_line = lines[start_idx]
        header_cells = [c.strip() for c in self._split_table_cells(header_line)]
        if not header_cells:
            return [], start_idx + 1

        idx = start_idx + 1
        # Skip the separator row (|---|---|).
        if idx < len(lines) and self._SEPARATOR_ROW.match(lines[idx].strip()):
            idx += 1

        rows: list[dict[str, Any]] = []
        table_start_line = idx
        while idx < len(lines) and self._TABLE_ROW.match(lines[idx].strip()):
            cells = [c.strip() for c in self._split_table_cells(lines[idx])]
            if len(cells) == len(header_cells):
                rows.append(dict(zip(header_cells, cells, strict=True)))
            idx += 1

        if rows:
            # Attach line-span provenance on the first row for repair targeting.
            rows[0]["_source_lines"] = (table_start_line + 1, idx)
        return rows, idx

    @staticmethod
    def _split_table_cells(row: str) -> list[str]:
        inner = row.strip().strip("|")
        return [c for c in inner.split("|")]

    # ------------------------------------------------------------------ #
    # Value parsing
    # ------------------------------------------------------------------ #

    def _normalize_label(self, raw_label: str) -> str | None:
        cleaned = raw_label.strip("*_` ").strip().lower()
        cleaned = re.sub(r"\s+", " ", cleaned)
        return self._LABEL_MAP.get(cleaned)

    def _parse_value(self, raw: str) -> Any:
        """Convert a raw Markdown cell value to Decimal when unambiguous."""
        value = raw.strip("*_` ").strip()
        value = self._CURRENCY_SYMBOLS.sub("", value)
        value = self._ISO_CURRENCY.sub("", value).strip()

        # Percent -> keep the number part; caller maps to reported_variance_pct.
        pct = self._PERCENT.search(value)
        if pct:
            try:
                return Decimal(pct.group(1))
            except (InvalidOperation, ValueError):
                return value

        # Strip commas in thousands separators: $1,240.50 -> 1240.50
        candidate = self._COMMAS.sub("", value)
        try:
            return Decimal(candidate)
        except (InvalidOperation, ValueError):
            return value

    @staticmethod
    def _to_decimal(value: Any) -> Any:
        if isinstance(value, Decimal):
            return value
        try:
            return Decimal(str(value))
        except (InvalidOperation, ValueError, TypeError):
            return value

    # ------------------------------------------------------------------ #
    # Citations
    # ------------------------------------------------------------------ #

    def _extract_citations(self, text: str) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()

        for pattern in (self._BRACKET_CITATION, self._BACKTICK_CITATION):
            for match in pattern.finditer(text):
                entity = match.group(1).strip()
                if entity and entity not in seen:
                    seen.add(entity)
                    found.append(entity)

        # Standalone entity IDs (e.g. INV-2026-0042) not already captured.
        for match in self._ENTITY_ID.finditer(text):
            entity = match.group(0)
            if entity not in seen:
                seen.add(entity)
                found.append(entity)

        return found
