"""Explicit exception hierarchy for ProofGate."""

from __future__ import annotations


class ProofGateError(Exception):
    """Base error for all ProofGate failures."""

    code: str = "PG_INTERNAL_ERROR"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code is not None:
            self.code = code


class PolicySyntaxError(ProofGateError):
    """Raised when a policy YAML or rule expression has invalid syntax."""

    code = "PG_POLICY_SYNTAX_ERROR"


class PolicyNotFoundError(PolicySyntaxError):
    """Raised when a policy file does not exist."""


class PolicySecurityError(ProofGateError):
    """Raised when an invariant expression violates AST security constraints."""

    code = "PG_POLICY_SECURITY_ERROR"


class VerificationEvaluationError(ProofGateError):
    """Raised when an invariant cannot be evaluated due to missing fields or invalid ops."""

    code = "PG_MISSING_CLAIM_FIELD"


class MissingFieldError(VerificationEvaluationError):
    """A referenced claim/source field is absent from the evaluation context.

    Subclassed so ``when_present`` rules can skip on *absent* fields only;
    type errors and arithmetic failures must still fail closed.
    """

    code = "PG_MISSING_CLAIM_FIELD"
