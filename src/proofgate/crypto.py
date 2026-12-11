"""Ed25519 cryptographic signing and offline verification for ProofGate receipts."""

from __future__ import annotations

import base64
from typing import TYPE_CHECKING

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)

from proofgate.graph.builder import canonical_json

if TYPE_CHECKING:
    from proofgate.models import VerifyResponse


def generate_ed25519_keypair() -> tuple[bytes, bytes]:
    """Generate a fresh Ed25519 (private_pem, public_pem) keypair."""
    private_key = Ed25519PrivateKey.generate()
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_pem, public_pem


def canonical_receipt_signing_payload(resp: VerifyResponse) -> str:
    """Build the canonical, deterministic string signed by Ed25519."""
    return canonical_json(
        {
            "idempotency_key": resp.idempotency_key,
            "status": resp.status.value,
            "source_hash": resp.source_hash,
            "output_hash": resp.output_hash,
            "policy_hash": resp.policy_hash,
            "verified_at": resp.verified_at.isoformat(),
        }
    )


def sign_receipt_ed25519(resp: VerifyResponse, private_key_pem: bytes) -> str:
    """Sign a VerifyResponse with an Ed25519 private key (base64 signature)."""
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("Expected an Ed25519 private key.")
    payload = canonical_receipt_signing_payload(resp).encode("utf-8")
    return base64.b64encode(key.sign(payload)).decode("ascii")


def validate_signing_key(private_key_pem: bytes) -> None:
    """Raise if the PEM is not a usable Ed25519 private key.

    Called at service startup so a malformed key fails fast instead of
    erroring on every verification request.
    """
    key = serialization.load_pem_private_key(private_key_pem, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise TypeError("Expected an Ed25519 private key.")


def verify_receipt_ed25519(
    resp: VerifyResponse, signature_b64: str, public_key_pem: bytes
) -> bool:
    """Verify a VerifyResponse's Ed25519 signature offline."""
    key = serialization.load_pem_public_key(public_key_pem)
    if not isinstance(key, Ed25519PublicKey):
        raise TypeError("Expected an Ed25519 public key.")
    payload = canonical_receipt_signing_payload(resp).encode("utf-8")
    try:
        sig = base64.b64decode(signature_b64, validate=True)
        key.verify(sig, payload)
        return True
    except (InvalidSignature, ValueError):
        return False
