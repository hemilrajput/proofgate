"""Command-line interface for ProofGate verification, policy validation, and receipt inspection."""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from proofgate.errors import PolicySecurityError, PolicySyntaxError
from proofgate.models import AIOutputInput, VerificationStatus, VerifyRequest
from proofgate.verifier.engine import verify
from proofgate.verifier.policy import load_policy

IDEMPOTENCY_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _load_source_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"Source file not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError("Source JSON must be an object")
    return data


def _load_ai_output(path: Path, fmt: str) -> AIOutputInput:
    if not path.is_file():
        raise FileNotFoundError(f"AI output file not found: {path}")
    raw = path.read_text(encoding="utf-8")
    resolved = ("markdown" if path.suffix.lower() in {".md", ".markdown"} else "json") if fmt == "auto" else fmt
    if resolved == "json":
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            raise ValueError("JSON AI output payload must be an object")
        return AIOutputInput(format="json", payload=parsed)
    return AIOutputInput(format="markdown", payload=raw)


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        policy = load_policy(args.policy)
        source_data = _load_source_json(Path(args.source))
        ai_output = _load_ai_output(args.output if isinstance(args.output, Path) else Path(args.output), args.format)
    except (FileNotFoundError, TypeError, ValueError, json.JSONDecodeError, PolicySyntaxError, PolicySecurityError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    req = VerifyRequest(
        request_id=args.request_id,
        policy_id=policy.policy_name,
        source_data=source_data,
        ai_output=ai_output,
    )
    resp = verify(req, policy)

    if args.json:
        print(resp.model_dump_json(indent=2))
    else:
        print(
            f"status={resp.status.value} checked={resp.summary.total_rules_checked} "
            f"blocking={resp.summary.blocking_failures} warnings={resp.summary.warnings} "
            f"latency_ms={resp.latency_ms}"
        )
        for v in resp.violations:
            print(f"  - [{v.severity.value}] {v.invariant_id} ({v.error_code.value}): {v.message}")

    return 0 if resp.status in (VerificationStatus.PASS, VerificationStatus.REPAIRED) else 2


def _cmd_validate_policy(args: argparse.Namespace) -> int:
    try:
        policy = load_policy(args.policy_path)
    except (PolicySyntaxError, PolicySecurityError) as exc:
        if args.json:
            print(json.dumps({"valid": False, "error": str(exc)}, indent=2))
        else:
            print(f"INVALID: {exc}", file=sys.stderr)
        return 1

    if args.json:
        print(
            json.dumps(
                {
                    "valid": True,
                    "policy_name": policy.policy_name,
                    "policy_hash": policy.policy_hash,
                    "rules": len(policy.invariants),
                },
                indent=2,
            )
        )
    else:
        print(
            f"VALID: {policy.policy_name} "
            f"(hash={policy.policy_hash}, rules={len(policy.invariants)})"
        )
    return 0


def _cmd_inspect_receipt(args: argparse.Namespace) -> int:
    # httpx lives in the ``repair`` extra; import lazily so plain
    # ``pip install .`` (without extras) doesn't break the CLI.
    import httpx  # noqa: PLC0415

    if not IDEMPOTENCY_HEX_RE.match(args.idempotency_key):
        print("ERROR: idempotency_key must be a 64-char lowercase hex SHA-256 digest", file=sys.stderr)
        return 1

    url = f"{args.api_url.rstrip('/')}/v1/receipts/{args.idempotency_key}"
    try:
        resp = httpx.get(url, timeout=args.timeout)
        resp.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"ERROR: failed to fetch receipt: {exc}", file=sys.stderr)
        return 1

    data = resp.json()
    if args.json:
        print(json.dumps(data, indent=2))
    else:
        print(f"status={data.get('status')} idempotency_key={data.get('idempotency_key')}")
    return 0


def _load_receipt(path: str) -> Any:
    """Load and validate a VerifyResponse receipt file, raising ValueError on bad input."""
    from pydantic import ValidationError

    from proofgate.models import VerifyResponse

    try:
        receipt_data = json.loads(Path(path).read_text(encoding="utf-8"))
        return VerifyResponse.model_validate(receipt_data)
    except (OSError, json.JSONDecodeError, ValidationError) as exc:
        raise ValueError(f"Invalid receipt file {path}: {exc}") from exc


def _cmd_verify_receipt(args: argparse.Namespace) -> int:
    from proofgate.crypto import verify_receipt_ed25519

    try:
        resp = _load_receipt(args.receipt_path)
        pubkey_pem = Path(args.pubkey).read_bytes()
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if not resp.ed25519_signature:
        print("INVALID: receipt has no ed25519_signature", file=sys.stderr)
        return 2

    try:
        valid = verify_receipt_ed25519(resp, resp.ed25519_signature, pubkey_pem)
    except (TypeError, ValueError) as exc:
        print(f"ERROR: invalid public key: {exc}", file=sys.stderr)
        return 1
    if valid:
        print(f"VALID: idempotency_key={resp.idempotency_key}")
        return 0
    print("INVALID: Ed25519 signature verification failed", file=sys.stderr)
    return 2


def _cmd_list_packs(args: argparse.Namespace) -> int:
    packs_dir = Path(args.packs_dir)
    if not packs_dir.is_dir():
        print(f"ERROR: packs directory not found: {packs_dir}", file=sys.stderr)
        return 1

    packs = []
    failed = False
    for path in sorted(packs_dir.glob("*.yaml")):
        try:
            policy = load_policy(path)
        except (PolicySyntaxError, PolicySecurityError) as exc:
            print(f"ERROR: invalid pack {path.name}: {exc}", file=sys.stderr)
            failed = True
            continue
        packs.append(
            {
                "file": path.name,
                "policy_name": policy.policy_name,
                "policy_version": policy.policy_version,
                "rules": len(policy.invariants),
            }
        )

    if args.json:
        print(json.dumps(packs, indent=2))
    else:
        for p in packs:
            print(f"{p['file']}: {p['policy_name']} (v{p['policy_version']}, {p['rules']} rules)")
    return 1 if failed else 0


def _cmd_explain(args: argparse.Namespace) -> int:
    try:
        resp = _load_receipt(args.receipt_path)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"Verification {resp.status.value}: "
        f"{resp.summary.passed}/{resp.summary.total_rules_checked} rules passed, "
        f"{resp.summary.blocking_failures} blocking, {resp.summary.warnings} warnings "
        f"({resp.latency_ms:.3f} ms)."
    )
    if resp.coverage is not None:
        pct = round(resp.coverage.coverage_ratio * 100, 1)
        print(
            f"Coverage: {resp.coverage.extracted_claims}/{resp.coverage.total_numeric_tokens} "
            f"claims extracted ({pct}%)."
        )
    if resp.violations:
        print("Violations:")
        for v in resp.violations:
            print(
                f"  - [{v.severity.value}] {v.invariant_id} ({v.error_code.value}) "
                f"at {v.claim_path}: {v.message}"
            )
    if resp.repair_lineage is not None:
        lin = resp.repair_lineage
        print(
            f"Repair: {lin.total_attempts} attempt(s), "
            f"aborted={lin.aborted_reason or 'none'}."
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="proofgate", description="ProofGate deterministic AI verification CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_verify = sub.add_parser("verify", help="Verify an AI output file against source JSON and a policy")
    p_verify.add_argument("--source", required=True, help="Path to ground-truth source JSON file")
    p_verify.add_argument("--output", required=True, help="Path to AI output JSON or Markdown file")
    p_verify.add_argument("--policy", required=True, help="Path to YAML verification policy")
    p_verify.add_argument("--format", choices=["auto", "json", "markdown"], default="auto")
    p_verify.add_argument("--request-id", default="req_cli")
    p_verify.add_argument("--json", action="store_true", help="Emit full VerifyResponse JSON")
    p_verify.set_defaults(func=_cmd_verify)

    p_val = sub.add_parser("validate-policy", help="Compile and security-check a YAML policy")
    p_val.add_argument("policy_path", help="Path to YAML verification policy")
    p_val.add_argument("--json", action="store_true")
    p_val.set_defaults(func=_cmd_validate_policy)

    p_rec = sub.add_parser("inspect-receipt", help="Fetch a stored ProofReceipt from the ProofGate API")
    p_rec.add_argument("idempotency_key", help="64-character hex idempotency key")
    p_rec.add_argument("--api-url", default="http://localhost:8000")
    p_rec.add_argument("--timeout", type=float, default=10.0)
    p_rec.add_argument("--json", action="store_true")
    p_rec.set_defaults(func=_cmd_inspect_receipt)

    p_vrec = sub.add_parser("verify-receipt", help="Verify a receipt JSON file offline with an Ed25519 public key")
    p_vrec.add_argument("receipt_path", help="Path to VerifyResponse JSON file")
    p_vrec.add_argument("--pubkey", required=True, help="Path to Ed25519 PEM public key")
    p_vrec.set_defaults(func=_cmd_verify_receipt)

    p_packs = sub.add_parser("list-packs", help="List and validate built-in domain policy packs")
    p_packs.add_argument("--packs-dir", default="config/packs", help="Directory containing policy pack YAML files")
    p_packs.add_argument("--json", action="store_true")
    p_packs.set_defaults(func=_cmd_list_packs)

    p_exp = sub.add_parser("explain", help="Narrate a VerifyResponse receipt JSON in plain English")
    p_exp.add_argument("receipt_path", help="Path to VerifyResponse JSON file")
    p_exp.set_defaults(func=_cmd_explain)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
