"""Regression tests for hardening fixes in extraction, repair scoping, and API wiring."""

from __future__ import annotations

import asyncio
import importlib
import json
import time
from pathlib import Path
from typing import Any

import pytest

from proofgate import AIOutputInput, VerifyRequest, load_policy, load_policy_from_dict, verify
from proofgate.crypto import generate_ed25519_keypair, verify_receipt_ed25519
from proofgate.errors import PolicyNotFoundError
from proofgate.extractor.markdown import MarkdownClaimExtractor
from proofgate.ledger.postgres import PostgresLedger, _redact_violation, load_migration_sql
from proofgate.models import ErrorCode, RepairConfig, VerificationStatus, VerifyResponse
from proofgate.repair import FakeRepairProvider, SurgicalRepairGraph
from proofgate.repair.provider import OpenAICompatibleProvider
from tests.unit.test_redis_lock_and_ledger import (
    FakePostgresConnection,
    FakeRedisClient,
    _make_pass_response,
    _make_request,
    _make_verify_request_body,
    _restore_app_module,
    _setup_app_context,
)

app_module = importlib.import_module("proofgate.api.app")

DEFAULT_POLICY = load_policy("config/default_policies.yaml")
SOURCE: dict[str, Any] = {
    "invoice_id": "INV-1",
    "line_items": [{"sku": "SKU-1", "amount": "300.00"}, {"sku": "SKU-2", "amount": "120.50"}],
    "tax_rate": "0.10",
    "discount_amount": "20.50",
}
TOTALS = "- Subtotal: $420.50\n- Tax: $42.05\n- Discount: $20.50\n- Grand total: $442.05\n"
CLAIMS = {"subtotal": 420.5, "tax_amount": 42.05, "discount_amount": 20.5, "grand_total": 442.05}


def _req(payload: Any, *, source: dict[str, Any] | None = None, attempts: int = 1) -> VerifyRequest:
    return VerifyRequest(
        request_id="r",
        policy_id="p",
        source_data=SOURCE if source is None else source,
        ai_output=AIOutputInput(format="markdown" if isinstance(payload, str) else "json", payload=payload),
        repair=RepairConfig(enabled=True, max_attempts=attempts),
    )


def _check(payload: Any, **kwargs: Any) -> VerifyResponse:
    return verify(_req(payload, **kwargs), DEFAULT_POLICY)


# --- extraction and verification -------------------------------------------


@pytest.mark.parametrize("header", ["SKU | Unit Price | Line Total", "SKU | unit_price | Amount"])
def test_line_total_is_compared_even_when_unit_price_comes_first(header):
    table = f"| {header} |\n|---|---|---|\n| SKU-1 | $150.00 | $300.00 |\n| SKU-2 | $120.50 | $120.50 |\n\n"
    assert _check(table + TOTALS).status == VerificationStatus.PASS
    assert _check(table.replace("$300.00", "$301.00") + TOTALS).status == VerificationStatus.FAIL


def test_unparseable_line_amount_is_reported_on_its_own_row():
    table = "| SKU | Amount |\n|---|---|\n| SKU-1 | lots |\n| SKU-2 | $120.50 |\n\n"
    violations = _check(table + TOTALS).violations
    assert [(v.claim_path, v.error_code) for v in violations] == [
        ("$.items[0].Amount", ErrorCode.INVARIANT_MISMATCH)
    ]


def test_line_amount_is_checked_against_quantity_times_unit_price():
    source = {**SOURCE, "line_items": [{"sku": "SKU-1", "qty": 2, "unit_price": "210.25"}]}
    policy = load_policy_from_dict(
        {"policy_name": "x", "invariants": [{"id": "L", "name": "l", "check_type": "LINE_ITEM_MATCH"}]}
    )
    good = verify(_req({"items": [{"sku": "SKU-1", "amount": 420.5}]}, source=source), policy)
    bad = verify(_req({"items": [{"sku": "SKU-1", "amount": 999}]}, source=source), policy)
    assert (good.status, bad.status) == (VerificationStatus.PASS, VerificationStatus.FAIL)


@pytest.mark.parametrize("value", ["4.205E+2", "NaN", "Infinity", "9.9E+999999", "4_20.50"])
def test_non_plain_markdown_numbers_never_pass(value):
    assert _check(TOTALS.replace("$420.50", value)).status == VerificationStatus.FAIL


def test_json_field_ending_in_conflict_is_not_a_conflicting_claim():
    assert _check({**CLAIMS, "schedule_conflict": "none"}).status == VerificationStatus.PASS


@pytest.mark.parametrize("expr", ["-claim.x > 0", "claim.x.y > 0", "sum(claim.x) > 0"])
def test_badly_typed_claims_fail_instead_of_raising(expr):
    policy = load_policy_from_dict({"policy_name": "x", "invariants": [{"id": "A", "name": "a", "expr": expr}]})
    assert verify(_req({"x": "abc"}), policy).status == VerificationStatus.FAIL


def test_nan_variance_fails_closed_instead_of_raising():
    source = {**SOURCE, "baseline_amount": 100, "current_amount": 110}
    resp = _check({**CLAIMS, "reported_variance_pct": float("nan")}, source=source)
    assert resp.status == VerificationStatus.FAIL


@pytest.mark.parametrize(
    "line",
    ["- " + " " * 200_000 + "x", "Note: a" + " " * 200_000 + "b", "- Tax: " + "9" * 200_000 + " x"],
    # Explicit ids: pytest exports the id through an env var, which Windows caps at 32 KB.
    ids=["leading-spaces", "interior-spaces", "digit-run"],
)
def test_adversarial_long_lines_extract_in_linear_time(line):
    start = time.perf_counter()
    MarkdownClaimExtractor().extract(line)
    # Quadratic scanning would take minutes; the margin only absorbs slow CI.
    assert time.perf_counter() - start < 3


# --- repair scope -----------------------------------------------------------


async def _repair(payload: Any, patch: Any) -> VerifyResponse:
    return await SurgicalRepairGraph(_req(payload), DEFAULT_POLICY, FakeRepairProvider(patch=patch)).run()


def _rejection(resp: VerifyResponse) -> str:
    assert resp.status == VerificationStatus.FAIL_CLOSED
    assert resp.repair_lineage is not None
    return resp.repair_lineage.attempts[0].rejection_reason or ""


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [{"notes": "edited"}, {"invented": 1}])
async def test_json_repair_rejects_edits_to_uncovered_fields(extra):
    broken = {**CLAIMS, "grand_total": 999, "notes": "original"}
    resp = await _repair(broken, {"$.grand_total": 442.05, **extra})
    assert "outside failing claims" in _rejection(resp)


@pytest.mark.asyncio
async def test_json_repair_applies_nested_claim_path():
    items = [{"sku": "SKU-1", "amount": 1, "note": "keep"}, {"sku": "SKU-2", "amount": 120.5}]
    resp = await _repair({**CLAIMS, "items": items}, {"$.items[0].amount": 300})
    assert resp.status == VerificationStatus.REPAIRED
    assert resp.repaired_output.payload["items"][0] == {"sku": "SKU-1", "amount": 300, "note": "keep"}

    resp = await _repair({**CLAIMS, "items": items}, {"$.items[0].amount": 300, "$.items[0].note": "x"})
    assert "outside failing claims" in _rejection(resp)


@pytest.mark.asyncio
async def test_unparseable_reply_is_a_rejected_attempt_for_json():
    patch = OpenAICompatibleProvider._extract_patch("Sorry, I cannot help.", "json")
    assert "not a JSON object" in _rejection(await _repair({**CLAIMS, "grand_total": 999}, patch))


BROKEN_MD = "Quarterly report\n" + TOTALS.replace("$442.05", "$999.00") + "Closing remarks\n"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reply",
    [
        '```json\n{"5": "- Grand total: $442.05"}\n```',
        BROKEN_MD.replace("$999.00", "$442.05"),
    ],
)
async def test_markdown_repair_changes_only_the_failing_line(reply):
    resp = await _repair(BROKEN_MD, OpenAICompatibleProvider._extract_patch(reply, "markdown"))
    assert resp.status == VerificationStatus.REPAIRED
    assert resp.repaired_output.payload == BROKEN_MD.replace("$999.00", "$442.05")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "patch",
    [
        {"5": "- Grand total: $442.05", "1": "Rewritten title"},
        {"5": "- Grand total: $442.05\nSmuggled line"},
        {"5": "- Grand total: $442.05", "append": "Smuggled line"},
        BROKEN_MD.replace("$999.00", "$442.05").replace("Closing", "Altered"),
        "- Grand total: $442.05",
    ],
)
async def test_markdown_repair_rejects_edits_to_passing_lines(patch):
    assert _rejection(await _repair(BROKEN_MD, patch))


@pytest.mark.asyncio
async def test_markdown_repair_may_append_a_missing_claim():
    resp = await _repair(TOTALS.replace("- Tax: $42.05\n", ""), {"append": "- Tax: $42.05"})
    assert resp.status == VerificationStatus.REPAIRED


@pytest.mark.asyncio
async def test_markdown_prompt_requests_line_patches_for_editable_lines():
    provider = FakeRepairProvider(patch={})
    await SurgicalRepairGraph(_req(BROKEN_MD), DEFAULT_POLICY, provider).run()
    slice_ = provider.calls[0]["ground_truth_slice"]
    assert "Quarterly report" not in slice_["editable_lines"].values()
    prompt = OpenAICompatibleProvider._build_prompt([], slice_, BROKEN_MD, "markdown")
    assert "line numbers" in prompt
    assert "- Grand total: $999.00" in prompt


# --- API, ledger, and packaging wiring --------------------------------------


def test_migration_ships_inside_the_package():
    assert "CREATE TABLE IF NOT EXISTS audit_runs" in load_migration_sql()


def test_unknown_repair_provider_is_a_startup_error(monkeypatch):
    monkeypatch.setenv("REPAIR_PROVIDER", "opnai")
    with pytest.raises(ValueError, match="opnai"):
        app_module._build_repair_provider()


def test_redaction_masks_pii_quoted_in_messages():
    redacted = _redact_violation(
        {
            "claim_path": "$.cited_email",
            "claimed_value": "user@example.com",
            "expected_value": "other@example.com",
            "message": "Phantom citation 'user@example.com'",
        }
    )
    assert "example.com" not in json.dumps(redacted)


@pytest.mark.asyncio
async def test_lifespan_loads_signing_key_and_receipts_are_signed(monkeypatch):
    private_pem, public_pem = generate_ed25519_keypair()

    class _Redis(FakeRedisClient):
        async def aclose(self) -> None: ...

    class _Pool:
        check_connection = None

        def __init__(self, *_args: Any, **_kwargs: Any) -> None: ...

        async def open(self, **_kwargs: Any) -> None: ...

        async def close(self) -> None: ...

    monkeypatch.setenv("PG_SIGNING_PRIVATE_KEY_PEM", private_pem.decode())
    monkeypatch.setenv("POLICY_DIR", str(Path("config").resolve()))
    monkeypatch.setattr(app_module.redis_async, "from_url", lambda *_a, **_k: _Redis())
    monkeypatch.setattr(app_module, "AsyncConnectionPool", _Pool)
    monkeypatch.setattr(app_module, "PooledConnectionSource", lambda _pool: _SchemaTolerantPostgres())
    for name in ("signing_private_key_pem", "repair_provider", "_redis_client", "_pg_pool"):
        monkeypatch.setattr(app_module, name, None)
    try:
        async with app_module.lifespan(app_module.app):
            resp = await app_module.verify_endpoint(_make_request(_make_verify_request_body()))
        receipt = VerifyResponse.model_validate_json(resp.body)
        assert receipt.ed25519_signature
        assert verify_receipt_ed25519(receipt, receipt.ed25519_signature, public_pem)
    finally:
        _restore_app_module()


class _SchemaTolerantPostgres(FakePostgresConnection):
    """Fake that ignores DDL, which the base fake would treat as an insert."""

    async def execute(self, query: str, *params: Any) -> Any:
        return await super().execute(query, *params) if params else None


@pytest.mark.asyncio
async def test_missing_policy_returns_404():
    with pytest.raises(PolicyNotFoundError):
        load_policy("config/nope.yaml")
    _setup_app_context()
    try:
        with pytest.raises(app_module.HTTPException) as exc:
            await app_module.verify_endpoint(_make_request(_make_verify_request_body(policy_id="nope")))
        assert exc.value.status_code == 404
    finally:
        _restore_app_module()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body", [b"\xff\xfe", b'{"a": ' + b"9" * 5000 + b"}"], ids=["bad-utf8", "oversized-int"]
)
async def test_undecodable_body_returns_422(body):
    _setup_app_context()
    try:
        with pytest.raises(app_module.HTTPException) as exc:
            await app_module.verify_endpoint(_make_request(body))
        assert exc.value.status_code == 422
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_slow_verification_does_not_block_health(monkeypatch):
    _setup_app_context()

    def slow_verify(_req: Any, _policy: Any) -> VerifyResponse:
        time.sleep(0.5)
        return _make_pass_response()

    monkeypatch.setattr(app_module, "verify", slow_verify)
    try:
        pending = asyncio.create_task(app_module.verify_endpoint(_make_request(_make_verify_request_body())))
        await asyncio.sleep(0.05)
        assert (await app_module.health()).status_code == 200
        assert not pending.done()
        assert (await pending).status_code == 200
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_receipt_stored_while_waiting_for_the_lock_is_replayed(monkeypatch):
    _, coordinator, _, _ = _setup_app_context()
    finished = _make_pass_response()
    acquire = coordinator.acquire_lock

    async def acquire_after_other_worker(key: str, worker_id: str, **kwargs: Any) -> bool:
        await coordinator.set_cached_receipt(key, finished)
        return await acquire(key, worker_id, **kwargs)

    monkeypatch.setattr(coordinator, "acquire_lock", acquire_after_other_worker)
    monkeypatch.setattr(app_module, "verify", lambda *_: pytest.fail("verified twice"))
    try:
        resp = await app_module.verify_endpoint(_make_request(_make_verify_request_body()))
        assert json.loads(resp.body)["idempotency_key"] == finished.idempotency_key
    finally:
        _restore_app_module()


@pytest.mark.asyncio
async def test_losing_an_insert_race_writes_no_orphan_violations():
    class _RacedPostgres(FakePostgresConnection):
        async def execute(self, query: str, *params: Any) -> Any:
            if "INSERT INTO audit_runs" in query:
                # ON CONFLICT DO NOTHING: the other process's row stays.
                self.audit_runs[params[17]] = {"id": "other-run"}
                return None
            return await super().execute(query, *params)

    conn = _RacedPostgres()
    failing = _check({**CLAIMS, "grand_total": 999})
    assert failing.violations
    await PostgresLedger(conn, migration_sql="").save_receipt(_req(CLAIMS), failing)
    assert conn.violations == []


@pytest.mark.asyncio
async def test_enabling_repair_after_a_failure_actually_repairs(monkeypatch):
    _, _, pg_conn, redis_client = _setup_app_context()
    provider = FakeRepairProvider(always_fail=True)
    monkeypatch.setattr(app_module, "repair_provider", provider)

    async def post(repair: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "request_id": "r",
            "policy_id": "default_policies",
            "source_data": SOURCE,
            "ai_output": {"format": "json", "payload": {**CLAIMS, "grand_total": 999}},
            "repair": repair,
        }
        resp = await app_module.verify_endpoint(_make_request(json.dumps(payload).encode()))
        return json.loads(resp.body)

    try:
        assert (await post({"enabled": False}))["status"] == "FAIL"
        exhausted = await post({"enabled": True, "max_attempts": 1})
        assert exhausted["status"] == "FAIL_CLOSED"
        assert len(pg_conn.audit_runs) == 2, "both outcomes must be durable"

        # Without Redis, each request still replays its own outcome from the ledger.
        redis_client._store.clear()
        assert (await post({"enabled": False}))["status"] == "FAIL"
        assert (await post({"enabled": True, "max_attempts": 1}))["status"] == "FAIL_CLOSED"
        assert len(provider.calls) == 1

        # Receipt lookup returns the latest outcome, with or without the cache.
        redis_client._store.clear()
        latest = await app_module.get_receipt(exhausted["idempotency_key"])
        assert json.loads(latest.body)["status"] == "FAIL_CLOSED"

        monkeypatch.setattr(app_module, "repair_provider", FakeRepairProvider(patch={"grand_total": 442.05}))
        repaired = await post({"enabled": True, "max_attempts": 2})
        assert repaired["status"] == "REPAIRED"

        # The ledger has no repaired_output, so an uncached repeat must still return one.
        redis_client._store.clear()
        assert (await post({"enabled": True, "max_attempts": 2}))["repaired_output"]
    finally:
        _restore_app_module()
