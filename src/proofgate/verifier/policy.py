"""YAML verification policy loader and startup compiler."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from proofgate.errors import PolicyNotFoundError, PolicySyntaxError
from proofgate.graph.builder import canonical_json, sha256_hex
from proofgate.models import CheckType, VerificationPolicy
from proofgate.verifier.ast_eval import SafeASTEvaluator


def load_policy_from_dict(raw: dict[str, Any]) -> VerificationPolicy:
    """Validate a raw policy dictionary and pre-compile all AST expressions."""
    if not isinstance(raw, dict):
        raise PolicySyntaxError("Policy document must be a YAML mapping")

    try:
        policy = VerificationPolicy.model_validate(raw)
    except ValidationError as exc:
        raise PolicySyntaxError(f"Invalid policy schema: {exc}") from exc

    for rule in policy.invariants:
        if rule.check_type == CheckType.SCHEMA_INVARIANT:
            raise PolicySyntaxError(f"Check type SCHEMA_INVARIANT for invariant '{rule.id}' is not implemented")
        if rule.check_type == CheckType.AST_EXPR:
            if not rule.expr:
                raise PolicySyntaxError(f"Invariant '{rule.id}' requires 'expr' for AST_EXPR")
            SafeASTEvaluator.compile(rule.expr)

    hash_payload = policy.model_dump(exclude={"policy_hash"}, mode="json")
    policy.policy_hash = sha256_hex(canonical_json(hash_payload))
    return policy


def load_policy(path: str | Path) -> VerificationPolicy:
    """Load, validate, and hash a YAML policy file."""
    policy_path = Path(path)
    if not policy_path.is_file():
        raise PolicyNotFoundError(f"Policy file not found: {policy_path}")

    try:
        raw = yaml.safe_load(policy_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise PolicySyntaxError(f"Malformed YAML in {policy_path}: {exc}") from exc

    return load_policy_from_dict(raw)
