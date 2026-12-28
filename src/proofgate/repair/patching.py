"""Scope-enforced application of LLM patches to JSON and Markdown payloads."""

from __future__ import annotations

import ast
import copy
import re
from collections.abc import Iterator
from typing import Any

from proofgate.extractor.markdown import MarkdownClaimExtractor
from proofgate.models import CheckType, ErrorCode, RuleViolation, VerificationPolicy

APPEND_KEY = "append"
_PATH_TOKEN = re.compile(r"\[(\d+)\]|([^.\[\]]+)")


class PatchRejectedError(ValueError):
    """A proposed patch is malformed or edits content outside the failing claims."""


def _strip_root(path: str) -> str:
    return path.removeprefix("$").removeprefix(".")


def _root_field(path: str) -> str:
    return re.split(r"[.\[]", _strip_root(path), maxsplit=1)[0]


def _referenced_claim_fields(expr: str) -> set[str]:
    """Collect every ``claim.<field>`` or ``claim["<field>"]`` in a policy expression."""
    fields: set[str] = set()
    for node in ast.walk(ast.parse(expr, mode="eval")):
        if not isinstance(node, (ast.Attribute, ast.Subscript)):
            continue
        if not (isinstance(node.value, ast.Name) and node.value.id == "claim"):
            continue
        if isinstance(node, ast.Attribute):
            fields.add(node.attr)
        elif isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            fields.add(node.slice.value)
    return fields


def repair_scope(violations: list[RuleViolation], policy: VerificationPolicy) -> set[str]:
    """Return the claim paths a repair may edit, without the leading ``$.``."""
    rules = {rule.id: rule for rule in policy.invariants}
    scope: set[str] = set()
    for violation in violations:
        rule = rules.get(violation.invariant_id)
        if rule is not None and rule.check_type == CheckType.AST_EXPR and rule.expr:
            # An equation fails as a whole: any of its operands may be the wrong one.
            scope |= _referenced_claim_fields(rule.expr)
        elif (
            rule is not None
            and rule.check_type == CheckType.LINE_ITEM_MATCH
            and violation.error_code == ErrorCode.INVARIANT_MISMATCH
        ):
            scope.add(_strip_root(violation.claim_path))
        else:
            # Phantom or missing entries need elements added to or removed from the list.
            scope.add(_root_field(violation.claim_path))
    scope.discard("")
    return scope


# ---------------------------------------------------------------------- #
# JSON
# ---------------------------------------------------------------------- #


def _set_path(payload: dict[str, Any], path: str, value: Any) -> None:
    """Assign ``value`` at a dotted/indexed path inside an existing structure."""
    if path in payload:
        payload[path] = value
        return
    tokens = [int(idx) if idx else name for idx, name in _PATH_TOKEN.findall(path)]
    if not tokens:
        raise PatchRejectedError(f"Unresolvable patch path '{path}'")
    target: Any = payload
    try:
        for token in tokens[:-1]:
            target = target[token]
        target[tokens[-1]] = value
    except (KeyError, IndexError, TypeError) as exc:
        raise PatchRejectedError(f"Unresolvable patch path '{path}'") from exc


def apply_json_patch(payload: dict[str, Any], patch: Any) -> dict[str, Any]:
    """Return a copy of ``payload`` with claim_path-keyed values replaced."""
    if not isinstance(patch, dict):
        raise PatchRejectedError("Repair response was not a JSON object")
    merged = copy.deepcopy(payload)
    for key, value in patch.items():
        _set_path(merged, _strip_root(str(key)), value)
    return merged


def _changed_paths(before: Any, after: Any, path: str = "") -> Iterator[str]:
    if isinstance(before, dict) and isinstance(after, dict):
        for key in before.keys() | after.keys():
            child = f"{path}.{key}" if path else str(key)
            if key not in before or key not in after:
                yield child
            else:
                yield from _changed_paths(before[key], after[key], child)
    elif isinstance(before, list) and isinstance(after, list) and len(before) == len(after):
        for idx, (old, new) in enumerate(zip(before, after, strict=True)):
            yield from _changed_paths(old, new, f"{path}[{idx}]")
    elif before != after:
        yield path


def out_of_scope_paths(
    before: dict[str, Any], after: dict[str, Any], scope: set[str]
) -> list[str]:
    """List changed paths that no failing claim covers."""
    return sorted(
        changed
        for changed in _changed_paths(before, after)
        if not any(
            changed == allowed or changed.startswith((f"{allowed}.", f"{allowed}["))
            for allowed in scope
        )
    )


# ---------------------------------------------------------------------- #
# Markdown
# ---------------------------------------------------------------------- #


def editable_markdown_lines(
    text: str, violations: list[RuleViolation], scope: set[str]
) -> dict[int, str]:
    """Map the 1-based line numbers behind failing claims to their current text."""
    lines = text.split("\n")
    claim_lines = MarkdownClaimExtractor().extract(text).claim_lines
    allowed: set[int] = set()
    for path in scope:
        # Row-level paths such as items[0].Amount resolve to that row's line.
        row = path.split(".", 1)[0]
        allowed.update(claim_lines.get(f"$.{path}") or claim_lines.get(f"$.{row}") or ())
    for violation in violations:
        if _root_field(violation.claim_path) == "cited_entities" and violation.claimed_value:
            allowed.update(
                n for n, line in enumerate(lines, start=1) if violation.claimed_value in line
            )
    return {n: lines[n - 1] for n in sorted(allowed)}


def _document_as_line_patch(original: list[str], text: str) -> dict[str, str]:
    """Reduce a full-document reply to the lines it actually changed."""
    proposed = text.split("\n")
    # LLMs routinely add or drop a trailing newline; that is not an edit.
    while len(proposed) > len(original) and proposed[-1] == "":
        proposed.pop()
    while len(proposed) < len(original) and original[len(proposed)] == "":
        proposed.append("")
    if len(proposed) != len(original):
        raise PatchRejectedError("Repair response added or removed lines")
    return {
        str(n): new
        for n, (old, new) in enumerate(zip(original, proposed, strict=True), start=1)
        if old != new
    }


def apply_markdown_patch(
    text: str, patch: dict[str, Any] | str, violations: list[RuleViolation], scope: set[str]
) -> str:
    """Splice replacement lines into ``text``, rejecting edits to passing lines."""
    lines = text.split("\n")
    line_patch = _document_as_line_patch(lines, patch) if isinstance(patch, str) else patch
    editable = editable_markdown_lines(text, violations, scope)
    # New lines are only legitimate when a required claim is absent.
    may_add_lines = any(v.error_code == ErrorCode.MISSING_CLAIM_FIELD for v in violations)

    appended: str | None = None
    for key, value in line_patch.items():
        if not isinstance(value, str):
            raise PatchRejectedError(f"Replacement for line {key} is not text")
        if ("\n" in value or key == APPEND_KEY) and not may_add_lines:
            raise PatchRejectedError("Adding lines is only allowed for missing claims")
        if key == APPEND_KEY:
            appended = value
            continue
        if not str(key).isdecimal() or int(key) not in editable:
            raise PatchRejectedError(f"Edit outside failing claims: line {key}")
        index = int(key) - 1
        carriage_return = "\r" if lines[index].endswith("\r") else ""
        lines[index] = value.rstrip("\r") + carriage_return

    result = "\n".join(lines)
    if appended is None:
        return result
    return f"{result.rstrip()}\n{appended}\n"
