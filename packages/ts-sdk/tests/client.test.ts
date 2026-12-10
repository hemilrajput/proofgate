import test from "node:test";
import assert from "node:assert/strict";
import { ProofGateClient, ProofGateError } from "../dist/index.js";

function jsonResponse(status: number, body: unknown, headers: Record<string, string> = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

test("verify() returns parsed VerifyResponse on 200 OK", async () => {
  const client = new ProofGateClient({
    baseUrl: "http://localhost:8000",
    fetchFn: async (url) => {
      assert.equal(url, "http://localhost:8000/v1/verify");
      return jsonResponse(200, {
        status: "PASS",
        idempotency_key: "a".repeat(64),
        source_hash: "b".repeat(64),
        output_hash: "c".repeat(64),
        policy_hash: "d".repeat(64),
        receipt_signature: "e".repeat(64),
        summary: { total_rules_checked: 4, passed: 4, warnings: 0, blocking_failures: 0 },
        violations: [],
        latency_ms: 3.1,
        verified_at: "2026-12-09T18:00:00Z",
      });
    },
  });

  const resp = await client.verify({
    request_id: "req_ts_1",
    policy_id: "default_policies",
    source_data: { invoice_id: "INV-1" },
    ai_output: { format: "json", payload: { subtotal: 10 } },
  });

  assert.equal(resp.status, "PASS");
  assert.equal(resp.summary.blocking_failures, 0);
});

test("verify() retries 409 PG_LOCK_CONTENTION using Retry-After and succeeds", async () => {
  let calls = 0;
  const sleptMs: number[] = [];
  const client = new ProofGateClient({
    baseUrl: "http://localhost:8000/",
    maxLockRetries: 2,
    retryJitterMs: 0,
    sleepFn: async (ms) => {
      sleptMs.push(ms);
    },
    fetchFn: async () => {
      calls += 1;
      if (calls === 1) {
        return jsonResponse(
          409,
          { status: "IN_PROGRESS_LOCKED", error_code: "PG_LOCK_CONTENTION", retry_after: 1 },
          { "Retry-After": "1" }
        );
      }
      return jsonResponse(200, {
        status: "PASS",
        idempotency_key: "a".repeat(64),
        source_hash: "b".repeat(64),
        output_hash: "c".repeat(64),
        policy_hash: "d".repeat(64),
        receipt_signature: "e".repeat(64),
        summary: { total_rules_checked: 4, passed: 4, warnings: 0, blocking_failures: 0 },
        violations: [],
        latency_ms: 1.5,
        verified_at: "2026-12-09T18:00:00Z",
      });
    },
  });

  const resp = await client.verify({
    request_id: "req_ts_retry",
    policy_id: "default_policies",
    source_data: {},
    ai_output: { format: "json", payload: {} },
  });

  assert.equal(calls, 2);
  assert.deepEqual(sleptMs, [1000]);
  assert.equal(resp.status, "PASS");
});

test("verify() throws ProofGateError when lock retries are exhausted", async () => {
  const client = new ProofGateClient({
    baseUrl: "http://localhost:8000",
    maxLockRetries: 1,
    retryJitterMs: 0,
    sleepFn: async () => {},
    fetchFn: async () =>
      jsonResponse(409, { error_code: "PG_LOCK_CONTENTION", message: "locked" }),
  });

  await assert.rejects(
    () =>
      client.verify({
        request_id: "req_lock_fail",
        policy_id: "default_policies",
        source_data: {},
        ai_output: { format: "json", payload: {} },
      }),
    (err) => err instanceof ProofGateError && err.httpStatus === 409 && err.errorCode === "PG_LOCK_CONTENTION"
  );
});

test("getReceipt(), validatePolicy(), and health() behave cleanly", async () => {
  const key = "f".repeat(64);
  const client = new ProofGateClient({
    baseUrl: "http://localhost:8000",
    fetchFn: async (url) => {
      if (String(url).endsWith(`/v1/receipts/${key}`)) {
        return jsonResponse(200, { idempotency_key: key, status: "REPAIRED" });
      }
      if (String(url).endsWith("/v1/policies/validate")) {
        return jsonResponse(200, { valid: true, policy_hash: "1".repeat(64) });
      }
      return jsonResponse(200, { status: "healthy" });
    },
  });

  await assert.rejects(() => client.getReceipt("not-a-hex-key"), ProofGateError);
  const receipt = await client.getReceipt(key);
  assert.equal(receipt.status, "REPAIRED");

  const val = await client.validatePolicy({ yaml_text: "policy_name: x\ninvariants: []" });
  assert.equal(val.valid, true);

  const health = await client.health();
  assert.equal(health.status, "healthy");
});
