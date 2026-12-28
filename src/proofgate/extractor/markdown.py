"""Deterministic Markdown claim extractor (zero LLM calls).

Parses semi-structured Markdown audit reports into structured claims plus
line-span provenance, so surgical repair knows exactly which lines to patch
without touching valid passing prose. Never calls an LLM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, ClassVar

from proofgate.graph.builder import MAX_NUMERIC_MAGNITUDE


@dataclass(frozen=True, slots=True)
class ExtractedMarkdownClaims:
    """Structured claims pulled from Markdown plus line-span provenance."""

    claims: dict[str, Any]
    source_spans: dict[str, tuple[int, int]]
    # Exact 1-based lines per claim path; spans may enclose unrelated lines.
    claim_lines: dict[str, tuple[int, ...]] = field(default_factory=dict)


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
    _TABLE_ROW = re.compile(r"^\s*\|(.+)\|\s*$")
    _SEPARATOR_ROW = re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+\s*$")

    # Citation / entity patterns.
    _BRACKET_CITATION = re.compile(r"\[ID:([A-Za-z0-9_-]+)\]")
    _BACKTICK_CITATION = re.compile(r"`([A-Za-z0-9_-]+)`")
    _ENTITY_ID = re.compile(
        r"\b(INV|SKU|CUST|ORD|TXN|ACC|REF)(?:[-_][A-Za-z0-9]+)+\b"
    )

    # Percent variance: +15.2% / -12.4%.
    # The lookbehind stops a long digit run from being rescanned at every offset.
    _PERCENT = re.compile(r"(?<![\d.])([+-]?\d+(?:\.\d+)?)\s*%")

    # Plain decimals only: Decimal() itself also accepts exponents, NaN and
    # Infinity, which must never enter policy math from LLM-controlled text.
    _PLAIN_DECIMAL = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)")

    # Standalone currency amounts in prose: $9,999,999, €42.05, USD 50.00, etc.
    _CURRENCY_AMOUNT = re.compile(
        r"(?:[\$€£₹]\s*|\b(?:USD|EUR|GBP|INR)\s*)"
        r"(\d[\d,]*(?:\.\d+)?)"
    )

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #

    def extract(self, text: str) -> ExtractedMarkdownClaims:
        """Extract deterministic claims and line spans from Markdown text."""
        claims: dict[str, Any] = {}
        spans: dict[str, tuple[int, int]] = {}
        claim_lines: dict[str, tuple[int, ...]] = {}

        lines = text.split("\n")

        # 1. Line-by-line: key/value metrics and Markdown tables.
        self._scan_lines(lines, claims, spans, claim_lines)

        # 2. Whole-text: inline citations (bracket / backtick / entity ID).
        cited = self._extract_citations(text)
        if cited:
            claims["cited_entities"] = cited
            spans["$.cited_entities"] = (1, len(lines))

        return ExtractedMarkdownClaims(claims=claims, source_spans=spans, claim_lines=claim_lines)

    # ------------------------------------------------------------------ #
    # Line scanning
    # ------------------------------------------------------------------ #

    def _scan_lines(
        self,
        lines: list[str],
        claims: dict[str, Any],
        spans: dict[str, tuple[int, int]],
        claim_lines: dict[str, tuple[int, ...]],
    ) -> None:
        idx = 0
        raw_kv_collected: dict[str, list[tuple[Any, int]]] = {}

        while idx < len(lines):
            line = lines[idx]
            stripped = line.strip()

            # Markdown table block: header -> separator -> data rows.
            if self._TABLE_ROW.match(stripped):
                table_start = idx + 1  # 1-based line number of header
                rows, row_lines, next_idx = self._consume_table(lines, idx)
                if rows:
                    offset = len(claims.get("items", []))
                    for pos, line_no in enumerate(row_lines, start=offset):
                        claim_lines[f"$.items[{pos}]"] = (line_no,)
                    claim_lines["$.items"] = claim_lines.get("$.items", ()) + tuple(row_lines)
                    claims.setdefault("items", []).extend(rows)
                    spans.setdefault("$.items", (table_start, next_idx))
                idx = max(idx + 1, next_idx)
                continue

            # Key/Value metric line: "- Subtotal: $420.50"
            raw_label, colon, raw_value = stripped.partition(":")
            if colon:
                label = self._normalize_label(raw_label)
                if label:
                    parsed = self._parse_value(raw_value)
                    raw_kv_collected.setdefault(label, []).append((parsed, idx + 1))
                else:
                    self._record_prose_amounts(raw_value, idx + 1, claims, spans, claim_lines)
            else:
                self._record_prose_amounts(stripped, idx + 1, claims, spans, claim_lines)
            idx += 1

        # Resolve collected KV claims: if multiple occurrences exist, ensure they agree.
        # If they disagree, store a conflict marker and emit a violation or invalid value.
        for label, occurrences in raw_kv_collected.items():
            values = [occ[0] for occ in occurrences]
            first_span = occurrences[0][1]
            last_span = occurrences[-1][1]
            claim_lines[f"$.{label}"] = tuple(occ[1] for occ in occurrences)
            if len(set(values)) > 1:
                # Conflicting claims (e.g. $999.00 followed by $442.05) -> store conflict flag
                claims[f"{label}_conflict"] = values
                claims[label] = values[-1]  # or keep last
                spans[f"$.{label}"] = (first_span, last_span)
            else:
                claims[label] = values[0]
                spans[f"$.{label}"] = (first_span, last_span)

    def _record_prose_amounts(
        self,
        text: str,
        line_no: int,
        claims: dict[str, Any],
        spans: dict[str, tuple[int, int]],
        claim_lines: dict[str, tuple[int, ...]],
    ) -> None:
        """Append currency amounts found in prose together with their line number."""
        amounts = self._extract_prose_amounts(text)
        if amounts:
            claims.setdefault("prose_amounts", []).extend(amounts)
            spans["$.prose_amounts"] = (line_no, line_no)
            claim_lines["$.prose_amounts"] = claim_lines.get("$.prose_amounts", ()) + (line_no,)

    def _consume_table(
        self, lines: list[str], start_idx: int
    ) -> tuple[list[dict[str, Any]], list[int], int]:
        """Consume a table block; return rows, their 1-based lines, and the next index."""
        header_line = lines[start_idx]
        header_cells = [c.strip() for c in self._split_table_cells(header_line)]
        if not header_cells:
            return [], [], start_idx + 1

        idx = start_idx + 1
        # Skip the separator row (|---|---|).
        if idx < len(lines) and self._SEPARATOR_ROW.match(lines[idx].strip()):
            idx += 1

        rows: list[dict[str, Any]] = []
        row_lines: list[int] = []
        table_start_line = idx
        while idx < len(lines) and self._TABLE_ROW.match(lines[idx].strip()):
            raw_cells = [c.strip() for c in self._split_table_cells(lines[idx])]
            if len(raw_cells) == len(header_cells):
                parsed_row = {}
                for h, rc in zip(header_cells, raw_cells, strict=True):
                    parsed_row[h] = self._parse_value(rc)
                    parsed_row[f"_{h}_raw"] = rc
                rows.append(parsed_row)
                row_lines.append(idx + 1)
            idx += 1

        if rows:
            rows[0]["_source_lines"] = (table_start_line + 1, idx)
        return rows, row_lines, idx

    @staticmethod
    def _split_table_cells(row: str) -> list[str]:
        inner = row.strip().strip("|")
        return [c for c in inner.split("|")]

    # ------------------------------------------------------------------ #
    # Value parsing
    # ------------------------------------------------------------------ #

    def _normalize_label(self, raw_label: str) -> str | None:
        cleaned = raw_label.strip().lstrip("•-").strip("*_` ").strip().lower()
        # Treat underscores as spaces so `tax_amount` maps to "tax amount".
        cleaned = cleaned.replace("_", " ")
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
            parsed_pct = self._plain_decimal(pct.group(1))
            return value if parsed_pct is None else parsed_pct

        # Strip commas in thousands separators: $1,240.50 -> 1240.50
        parsed = self._plain_decimal(self._COMMAS.sub("", value))
        return value if parsed is None else parsed

    @classmethod
    def _plain_decimal(cls, text: str) -> Decimal | None:
        """Parse a plain, finite, bounded decimal string; None for anything else."""
        if not cls._PLAIN_DECIMAL.fullmatch(text):
            return None
        parsed = Decimal(text)
        return parsed if abs(parsed) <= MAX_NUMERIC_MAGNITUDE else None

    def _extract_prose_amounts(self, line: str) -> list[Decimal]:
        """Extract standalone currency amounts from a prose line.

        Only lines that are NOT key/value or table rows reach here. This
        catches standalone figures like "we owe $9,999,999" so they can be
        verified against ground-truth totals instead of slipping through.
        """
        amounts: list[Decimal] = []
        for match in self._CURRENCY_AMOUNT.finditer(line):
            # Kept even when out of range, so an absurd figure fails its rule
            # instead of silently disappearing from verification.
            amounts.append(Decimal(self._COMMAS.sub("", match.group(1))))
        return amounts

    # ------------------------------------------------------------------ #
    # Citations
    # ------------------------------------------------------------------ #

    def _extract_citations(self, text: str) -> list[str]:
        found: list[str] = []
        seen: set[str] = set()

        # Bracket citations [ID:...] are explicit and always count.
        for match in self._BRACKET_CITATION.finditer(text):
            entity = match.group(1).strip()
            if entity and entity not in seen:
                seen.add(entity)
                found.append(entity)

        # Backtick spans are a heuristic: only count them when they look like
        # an entity ID (SKU-205, INV-2026-0042), never arbitrary field names
        # like `grand_total` -- otherwise every backticked field name would
        # become a phantom citation.
        for match in self._BACKTICK_CITATION.finditer(text):
            entity = match.group(1).strip()
            if entity and entity not in seen and self._ENTITY_ID.fullmatch(entity):
                seen.add(entity)
                found.append(entity)

        # Standalone entity IDs (e.g. INV-2026-0042) not already captured.
        for match in self._ENTITY_ID.finditer(text):
            entity = match.group(0)
            if entity not in seen:
                seen.add(entity)
                found.append(entity)

        return found
