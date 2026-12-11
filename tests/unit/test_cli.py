"""Unit tests for ProofGate CLI commands."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from proofgate import cli

DEFAULT_POLICY = Path(__file__).resolve().parents[2] / "config" / "default_policies.yaml"


def test_cli_validate_policy_valid_and_malicious(tmp_path: Path, capsys) -> None:
    rc = cli.main(["validate-policy", str(DEFAULT_POLICY), "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is True
    assert len(payload["policy_hash"]) == 64

    bad_policy = tmp_path / "evil.yaml"
    bad_policy.write_text(
        "policy_name: evil\ninvariants:\n  - id: E1\n    name: rce\n    expr: \"eval('1+1')\"\n",
        encoding="utf-8",
    )
    rc_bad = cli.main(["validate-policy", str(bad_policy), "--json"])
    assert rc_bad == 1
    assert json.loads(capsys.readouterr().out)["valid"] is False


def test_cli_verify_json_pass_and_fail_exit_codes(tmp_path: Path, capsys) -> None:
    src = tmp_path / "source.json"
    src.write_text(
        json.dumps(
            {
                "invoice_id": "INV-10",
                "line_items": [{"sku": "SKU-1", "amount": "100.00"}],
                "tax_rate": "0.10",
                "discount_amount": "0.00",
            }
        ),
        encoding="utf-8",
    )
    ok_out = tmp_path / "ok.json"
    ok_out.write_text(
        json.dumps(
            {
                "cited_invoice_id": "INV-10",
                "cited_skus": ["SKU-1"],
                "subtotal": 100.0,
                "tax_amount": 10.0,
                "discount_amount": 0.0,
                "grand_total": 110.0,
            }
        ),
        encoding="utf-8",
    )

    rc_ok = cli.main(
        ["verify", "--source", str(src), "--output", str(ok_out), "--policy", str(DEFAULT_POLICY), "--json"]
    )
    assert rc_ok == 0
    assert json.loads(capsys.readouterr().out)["status"] == "PASS"

    bad_out = tmp_path / "bad.json"
    bad_out.write_text(
        json.dumps(
            {
                "cited_invoice_id": "INV-10",
                "cited_skus": ["SKU-1"],
                "subtotal": 100.0,
                "tax_amount": 10.0,
                "discount_amount": 0.0,
                "grand_total": 999.0,
            }
        ),
        encoding="utf-8",
    )
    rc_fail = cli.main(
        ["verify", "--source", str(src), "--output", str(bad_out), "--policy", str(DEFAULT_POLICY), "--json"]
    )
    assert rc_fail == 2
    assert json.loads(capsys.readouterr().out)["status"] == "FAIL"


def test_cli_verify_markdown_and_inspect_receipt_validation(tmp_path: Path, capsys, monkeypatch) -> None:
    src = tmp_path / "source.json"
    src.write_text(
        json.dumps(
            {
                "invoice_id": "INV-10",
                "line_items": [{"sku": "SKU-1", "amount": "50.00"}],
                "tax_rate": "0.10",
                "discount_amount": "0.00",
            }
        ),
        encoding="utf-8",
    )
    md = tmp_path / "report.md"
    md.write_text(
        "Invoice [ID:INV-10] (`SKU-1`)\n- Subtotal: $50.00\n- Tax Amount: $5.00\n- Discount Amount: $0.00\n- Grand Total: $55.00\n",
        encoding="utf-8",
    )
    rc = cli.main(["verify", "--source", str(src), "--output", str(md), "--policy", str(DEFAULT_POLICY)])
    assert rc == 0
    assert "status=PASS" in capsys.readouterr().out

    # Invalid receipt key fails fast without network call.
    assert cli.main(["inspect-receipt", "bad_key"]) == 1
    capsys.readouterr()

    key = "a" * 64
    monkeypatch.setattr(
        httpx,
        "get",
        lambda url, timeout=10.0: httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"status": "PASS", "idempotency_key": key},
        ),
    )
    assert cli.main(["inspect-receipt", key, "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["idempotency_key"] == key


def test_cli_handles_missing_and_malformed_inputs_without_traceback(tmp_path: Path, capsys) -> None:
    """CLI commands return exit code 1 with a clean error instead of raising."""
    assert cli.main(["verify-receipt", str(tmp_path / "missing.json"), "--pubkey", str(tmp_path / "k.pub")]) == 1
    capsys.readouterr()

    bad_receipt = tmp_path / "bad.json"
    bad_receipt.write_text("{not valid json", encoding="utf-8")
    assert cli.main(["explain", str(bad_receipt)]) == 1
    capsys.readouterr()

    packs = tmp_path / "packs"
    packs.mkdir()
    (packs / "evil.yaml").write_text(
        "policy_name: evil\ninvariants:\n  - id: E1\n    name: rce\n    expr: \"eval('1+1')\"\n",
        encoding="utf-8",
    )
    assert cli.main(["list-packs", "--packs-dir", str(packs)]) == 1
