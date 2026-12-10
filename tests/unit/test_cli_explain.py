"""Unit tests for `proofgate explain` CLI command."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from proofgate.cli import main as cli_main
from proofgate.models import (
    ErrorCode,
    ExtractionCoverage,
    RepairAttemptRecord,
    RepairLineage,
    RuleViolation,
    Severity,
    VerificationStatus,
    VerificationSummary,
    VerifyResponse,
)


def test_cli_explain_outputs_plain_english(tmp_path: Path, capsys):
    resp = VerifyResponse(
        status=VerificationStatus.REPAIRED,
        idempotency_key="a" * 64,
        source_hash="b" * 64,
        output_hash="c" * 64,
        policy_hash="d" * 64,
        receipt_signature="e" * 64,
        summary=VerificationSummary(
            total_rules_checked=3,
            passed=2,
            warnings=0,
            blocking_failures=1,
        ),
        violations=[
            RuleViolation(
                invariant_id="INV-002",
                severity=Severity.BLOCKING,
                error_code=ErrorCode.INVARIANT_MISMATCH,
                claim_path="$.grand_total",
                message="Grand total mismatch",
            )
        ],
        coverage=ExtractionCoverage(
            extracted_claims=4,
            total_numeric_tokens=5,
            coverage_ratio=0.8,
        ),
        repair_lineage=RepairLineage(
            original_output_hash="0" * 64,
            final_output_hash="c" * 64,
            total_attempts=1,
            attempts=[
                RepairAttemptRecord(
                    attempt_number=1,
                    target_nodes=["INV-002"],
                    patch_diff='{"grand_total": 110.0}',
                    violations_before=1,
                    violations_after=0,
                    accepted=True,
                )
            ],
        ),
        latency_ms=0.512,
        verified_at=datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC),
    )

    receipt_file = tmp_path / "receipt.json"
    receipt_file.write_text(resp.model_dump_json(), encoding="utf-8")

    assert cli_main(["explain", str(receipt_file)]) == 0
    out = capsys.readouterr().out
    assert "Verification REPAIRED: 2/3 rules passed" in out
    assert "Coverage: 4/5 claims extracted (80.0%)." in out
    assert "INV-002 (PG_INVARIANT_MISMATCH)" in out
    assert "Repair: 1 attempt(s), aborted=none." in out
