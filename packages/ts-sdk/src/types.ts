/** Severity level for a verification invariant. */
export type Severity = "BLOCKING" | "WARNING";

/** Verification outcome emitted by ProofGate. */
export type VerificationStatus =
  | "PASS"
  | "FAIL"
  | "REPAIRED"
  | "FAIL_CLOSED"
  | "IN_PROGRESS_LOCKED";

/** Standardized machine-readable ProofGate error codes. */
export type ErrorCode =
  | "PG_INVARIANT_MISMATCH"
  | "PG_PHANTOM_CITATION"
  | "PG_VARIANCE_DRIFT"
  | "PG_MISSING_CLAIM_FIELD"
  | "PG_POLICY_SYNTAX_ERROR"
  | "PG_POLICY_SECURITY_ERROR"
  | "PG_LOCK_CONTENTION"
  | "PG_REPAIR_EXHAUSTED";

export interface AIOutputInput {
  format: "json" | "markdown";
  payload: Record<string, unknown> | string;
}

export interface RepairConfig {
  enabled?: boolean;
  max_attempts?: number;
  max_tokens?: number;
  failure_mode?: "FAIL_CLOSED" | "FAIL_OPEN";
}

export interface VerifyRequest {
  request_id: string;
  policy_id: string;
  source_data: Record<string, unknown>;
  ai_output: AIOutputInput;
  repair?: RepairConfig;
}

export interface RuleViolation {
  invariant_id: string;
  severity: Severity;
  error_code: ErrorCode;
  claim_path: string;
  claimed_value?: string | null;
  expected_value?: string | null;
  delta?: string | null;
  message: string;
}

export interface VerificationSummary {
  total_rules_checked: number;
  passed: number;
  warnings: number;
  blocking_failures: number;
}

export interface ExtractionCoverage {
  extracted_claims: number;
  total_numeric_tokens: number;
  coverage_ratio: number;
}

export interface RepairAttemptRecord {
  attempt_number: number;
  target_nodes: string[];
  patch_diff: string;
  violations_before: number;
  violations_after: number;
  accepted: boolean;
  rejection_reason?: string | null;
}

export interface RepairLineage {
  original_output_hash: string;
  final_output_hash: string;
  total_attempts: number;
  aborted_reason?: string | null;
  attempts: RepairAttemptRecord[];
}

export interface VerifyResponse {
  status: VerificationStatus;
  idempotency_key: string;
  source_hash: string;
  output_hash: string;
  policy_hash: string;
  receipt_signature: string;
  ed25519_signature?: string | null;
  summary: VerificationSummary;
  violations: RuleViolation[];
  coverage?: ExtractionCoverage | null;
  repair_lineage?: RepairLineage | null;
  repaired_output?: AIOutputInput | null;
  latency_ms: number;
  verified_at: string;
}

export interface ValidatePolicyRequest {
  yaml_text?: string;
  policy?: Record<string, unknown>;
}

export interface ValidatePolicyResponse {
  valid: boolean;
  policy_hash: string;
}

export interface HealthResponse {
  status: "healthy" | "degraded";
  redis?: boolean;
  postgres?: boolean;
}
