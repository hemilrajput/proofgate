"""Unit tests for built-in domain policy packs and list-packs CLI."""

from __future__ import annotations

from pathlib import Path

from proofgate import AIOutputInput, VerificationStatus, VerifyRequest, load_policy, verify
from proofgate.cli import main as cli_main

PACKS_DIR = Path("config/packs")


def test_list_packs_cli_succeeds():
    assert cli_main(["list-packs", "--packs-dir", str(PACKS_DIR), "--json"]) == 0


def test_sql_analytics_pack_pass_and_fail():
    policy = load_policy(PACKS_DIR / "sql_analytics.yaml")
    source = {"row_count": 42, "total_revenue": "12500.50", "tables": ["orders", "customers"]}

    ok = verify(
        VerifyRequest(
            request_id="sql-1",
            policy_id="sql_analytics",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={"row_count": 42, "total_revenue": 12500.50, "cited_tables": ["orders"]},
            ),
        ),
        policy,
    )
    assert ok.status == VerificationStatus.PASS

    bad = verify(
        VerifyRequest(
            request_id="sql-2",
            policy_id="sql_analytics",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={"row_count": 99, "total_revenue": 100.00},
            ),
        ),
        policy,
    )
    assert bad.status == VerificationStatus.FAIL
    assert bad.summary.blocking_failures == 2


def test_rag_citations_pack_pass_and_fail():
    policy = load_policy(PACKS_DIR / "rag_citations.yaml")
    source = {"chunk_count": 2, "min_relevance_score": "0.75"}

    ok = verify(
        VerifyRequest(
            request_id="rag-1",
            policy_id="rag_citations",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={"citation_count": 1, "avg_relevance_score": 0.85},
            ),
        ),
        policy,
    )
    assert ok.status == VerificationStatus.PASS

    bad = verify(
        VerifyRequest(
            request_id="rag-2",
            policy_id="rag_citations",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={"citation_count": 5, "avg_relevance_score": 0.85},
            ),
        ),
        policy,
    )
    assert bad.status == VerificationStatus.FAIL


def test_clinical_dosage_pack_pass_and_fail():
    policy = load_policy(PACKS_DIR / "clinical_dosage.yaml")
    source = {
        "min_effective_dose_mg": "50",
        "max_safe_dose_mg": "200",
        "approved_drugs": ["amoxicillin"],
    }

    ok = verify(
        VerifyRequest(
            request_id="med-1",
            policy_id="clinical_dosage",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={"daily_dose_mg": 100, "cited_drugs": ["amoxicillin"]},
            ),
        ),
        policy,
    )
    assert ok.status == VerificationStatus.PASS

    bad = verify(
        VerifyRequest(
            request_id="med-2",
            policy_id="clinical_dosage",
            source_data=source,
            ai_output=AIOutputInput(
                format="json",
                payload={"daily_dose_mg": 500, "cited_drugs": ["unapproved_drug"]},
            ),
        ),
        policy,
    )
    assert bad.status == VerificationStatus.FAIL
    assert bad.summary.blocking_failures == 1
