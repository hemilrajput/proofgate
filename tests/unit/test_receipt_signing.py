"""Unit tests for Ed25519 receipt signing and offline CLI verification."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from proofgate.cli import main as cli_main
from proofgate.crypto import (
    generate_ed25519_keypair,
    sign_receipt_ed25519,
    verify_receipt_ed25519,
)
from proofgate.models import (
    VerificationStatus,
    VerificationSummary,
    VerifyResponse,
)


def _sample_receipt() -> VerifyResponse:
    return VerifyResponse(
        status=VerificationStatus.PASS,
        idempotency_key="a" * 64,
        source_hash="b" * 64,
        output_hash="c" * 64,
        policy_hash="d" * 64,
        receipt_signature="e" * 64,
        summary=VerificationSummary(
            total_rules_checked=2,
            passed=2,
            warnings=0,
            blocking_failures=0,
        ),
        violations=[],
        latency_ms=0.42,
        verified_at=datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC),
    )


def test_ed25519_sign_and_verify_roundtrip():
    priv_pem, pub_pem = generate_ed25519_keypair()
    receipt = _sample_receipt()

    sig = sign_receipt_ed25519(receipt, priv_pem)
    assert verify_receipt_ed25519(receipt, sig, pub_pem) is True

    tampered = receipt.model_copy(update={"output_hash": "f" * 64})
    assert verify_receipt_ed25519(tampered, sig, pub_pem) is False


def test_validate_signing_key_rejects_garbage():
    from proofgate.crypto import validate_signing_key

    validate_signing_key(generate_ed25519_keypair()[0])  # valid key passes
    try:
        validate_signing_key(b"not a pem key")
    except ValueError:
        pass
    else:
        raise AssertionError("validate_signing_key should reject a malformed key")


def test_cli_verify_receipt_valid_and_tampered(tmp_path: Path):
    priv_pem, pub_pem = generate_ed25519_keypair()
    receipt = _sample_receipt()
    sig = sign_receipt_ed25519(receipt, priv_pem)
    signed_receipt = receipt.model_copy(update={"ed25519_signature": sig})

    pub_file = tmp_path / "key.pub"
    pub_file.write_bytes(pub_pem)

    receipt_file = tmp_path / "receipt.json"
    receipt_file.write_text(signed_receipt.model_dump_json(), encoding="utf-8")

    assert cli_main(["verify-receipt", str(receipt_file), "--pubkey", str(pub_file)]) == 0

    tampered = signed_receipt.model_copy(update={"status": VerificationStatus.FAIL})
    receipt_file.write_text(tampered.model_dump_json(), encoding="utf-8")
    assert cli_main(["verify-receipt", str(receipt_file), "--pubkey", str(pub_file)]) == 2
