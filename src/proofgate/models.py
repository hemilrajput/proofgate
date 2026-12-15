"""Typed Pydantic v2 contracts for ProofGate requests, policies, and receipts."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field


class Severity(StrEnum):
    BLOCKING = "BLOCKING"
    WARNING = "WARNING"


class VerificationStatus(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    REPAIRED = "REPAIRED"
    FAIL_CLOSED = "FAIL_CLOSED"
    IN_PROGRESS_LOCKED = "IN_PROGRESS_LOCKED"


class CheckType(StrEnum):
    AST_EXPR = "AST_EXPR"
    GROUNDING_REF = "GROUNDING_REF"
    VARIANCE_CHECK = "VARIANCE_CHECK"
    LINE_ITEM_MATCH = "LINE_ITEM_MATCH"
    SCHEMA_INVARIANT = "SCHEMA_INVARIANT"


class ErrorCode(StrEnum):
    INVARIANT_MISMATCH = "PG_INVARIANT_MISMATCH"
    PHANTOM_CITATION = "PG_PHANTOM_CITATION"
    VARIANCE_DRIFT = "PG_VARIANCE_DRIFT"
    MISSING_CLAIM_FIELD = "PG_MISSING_CLAIM_FIELD"
    CONFLICTING_CLAIM = "PG_CONFLICTING_CLAIM"
    POLICY_SYNTAX_ERROR = "PG_POLICY_SYNTAX_ERROR"
    POLICY_SECURITY_ERROR = "PG_POLICY_SECURITY_ERROR"
    LOCK_CONTENTION = "PG_LOCK_CONTENTION"
    REPAIR_EXHAUSTED = "PG_REPAIR_EXHAUSTED"


class AIOutputInput(BaseModel):
    format: Literal["json", "markdown"] = "json"
    payload: dict[str, Any] | str


class RepairConfig(BaseModel):
    enabled: bool = False
    max_attempts: int = Field(default=3, ge=1, le=5)
    max_tokens: int | None = Field(default=None, ge=1)
    failure_mode: Literal["FAIL_CLOSED", "FAIL_OPEN"] = "FAIL_CLOSED"


class RepairAttemptRecord(BaseModel):
    attempt_number: int
    target_nodes: list[str]
    patch_diff: str
    violations_before: int
    violations_after: int
    accepted: bool
    rejection_reason: str | None = None


class RepairLineage(BaseModel):
    original_output_hash: str
    final_output_hash: str
    total_attempts: int
    aborted_reason: str | None = None
    attempts: list[RepairAttemptRecord] = Field(default_factory=list)


class VerifyRequest(BaseModel):
    request_id: str = Field(min_length=1, max_length=64)
    policy_id: str = Field(min_length=1, max_length=128)
    source_data: dict[str, Any]
    ai_output: AIOutputInput
    repair: RepairConfig = Field(default_factory=RepairConfig)


class RuleViolation(BaseModel):
    invariant_id: str
    severity: Severity
    error_code: ErrorCode
    claim_path: str
    claimed_value: str | None = None
    expected_value: str | None = None
    delta: str | None = None
    message: str


class VerificationSummary(BaseModel):
    total_rules_checked: int
    passed: int
    warnings: int
    blocking_failures: int


class ExtractionCoverage(BaseModel):
    extracted_claims: int
    total_numeric_tokens: int
    coverage_ratio: float


class VerifyResponse(BaseModel):
    status: VerificationStatus
    idempotency_key: str
    source_hash: str
    output_hash: str
    policy_hash: str
    receipt_signature: str
    ed25519_signature: str | None = None
    summary: VerificationSummary
    violations: list[RuleViolation] = Field(default_factory=list)
    coverage: ExtractionCoverage | None = None
    repair_lineage: RepairLineage | None = None
    repaired_output: Any | None = None
    latency_ms: float
    verified_at: datetime


class InvariantRule(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=128)
    description: str = ""
    check_type: CheckType = CheckType.AST_EXPR
    expr: str | None = None
    target_fields: list[str] | None = None
    baseline_field: str | None = None
    current_field: str | None = None
    claimed_pct_field: str | None = None
    tolerance: float | None = Field(default=None, ge=0.0)
    severity: Severity = Severity.BLOCKING
    when_present: bool = False


class NumericTolerances(BaseModel):
    currency_abs_tolerance: float = Field(default=0.01, ge=0.0)
    percentage_abs_tolerance: float = Field(default=0.05, ge=0.0)


class VerificationPolicy(BaseModel):
    policy_version: str = "1.0"
    policy_name: str = Field(min_length=1, max_length=128)
    numeric_tolerances: NumericTolerances = Field(default_factory=NumericTolerances)
    invariants: list[InvariantRule] = Field(default_factory=list)
    policy_hash: str = ""
