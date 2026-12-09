import type {
  ErrorCode,
  HealthResponse,
  RuleViolation,
  ValidatePolicyRequest,
  ValidatePolicyResponse,
  VerifyRequest,
  VerifyResponse,
} from "./types.js";

const HEX64_RE = /^[0-9a-f]{64}$/;

export interface ProofGateClientOptions {
  baseUrl: string;
  timeoutMs?: number;
  maxLockRetries?: number;
  retryJitterMs?: number;
  fetchFn?: typeof fetch;
  sleepFn?: (ms: number) => Promise<void>;
}

export class ProofGateError extends Error {
  readonly httpStatus: number;
  readonly errorCode: ErrorCode | string;
  readonly violations: RuleViolation[];

  constructor(
    message: string,
    options: {
      httpStatus: number;
      errorCode?: ErrorCode | string;
      violations?: RuleViolation[];
    }
  ) {
    super(message);
    this.name = "ProofGateError";
    this.httpStatus = options.httpStatus;
    this.errorCode = options.errorCode ?? "PG_HTTP_ERROR";
    this.violations = options.violations ?? [];
  }
}

async function defaultSleep(ms: number): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms));
}

export class ProofGateClient {
  private readonly baseUrl: string;
  private readonly timeoutMs: number;
  private readonly maxLockRetries: number;
  private readonly retryJitterMs: number;
  private readonly fetchFn: typeof fetch;
  private readonly sleepFn: (ms: number) => Promise<void>;

  constructor(options: ProofGateClientOptions) {
    if (!options.baseUrl) {
      throw new Error("ProofGateClient requires a non-empty baseUrl");
    }
    this.baseUrl = options.baseUrl.replace(/\/+$/, "");
    this.timeoutMs = options.timeoutMs ?? 15_000;
    this.maxLockRetries = options.maxLockRetries ?? 3;
    this.retryJitterMs = options.retryJitterMs ?? 100;
    this.fetchFn = options.fetchFn ?? globalThis.fetch;
    this.sleepFn = options.sleepFn ?? defaultSleep;
  }

  /** Verify AI output against source data with automatic 409 lock-contention backoff. */
  async verify(request: VerifyRequest): Promise<VerifyResponse> {
    let attempt = 0;
    while (true) {
      const resp = await this.rawFetch("/v1/verify", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(request),
      });

      if (resp.status === 409) {
        const body = await this.safeJson(resp);
        if (attempt < this.maxLockRetries) {
          attempt += 1;
          const retryAfterSec = Number(resp.headers.get("Retry-After") ?? body.retry_after ?? 1);
          const baseMs = Number.isFinite(retryAfterSec) ? Math.max(0, retryAfterSec * 1000) : 1000;
          const jitter = Math.floor(Math.random() * (this.retryJitterMs + 1));
          await this.sleepFn(baseMs + jitter);
          continue;
        }
        throw new ProofGateError(
          String(body.message ?? "Verification lock contention retries exhausted"),
          { httpStatus: 409, errorCode: String(body.error_code ?? "PG_LOCK_CONTENTION") }
        );
      }

      return this.parseOrThrow<VerifyResponse>(resp);
    }
  }

  /** Retrieve an existing ProofReceipt by its 64-character SHA-256 idempotency key. */
  async getReceipt(idempotencyKey: string): Promise<VerifyResponse> {
    if (!HEX64_RE.test(idempotencyKey)) {
      throw new ProofGateError("idempotencyKey must be a 64-char lowercase hex string", {
        httpStatus: 400,
        errorCode: "PG_INVALID_KEY",
      });
    }
    const resp = await this.rawFetch(`/v1/receipts/${idempotencyKey}`, { method: "GET" });
    return this.parseOrThrow<VerifyResponse>(resp);
  }

  /** Compile and security-check a YAML or JSON verification policy remotely. */
  async validatePolicy(input: ValidatePolicyRequest): Promise<ValidatePolicyResponse> {
    const resp = await this.rawFetch("/v1/policies/validate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(input),
    });
    return this.parseOrThrow<ValidatePolicyResponse>(resp);
  }

  /** Check ProofGate API liveness and Redis/Postgres connectivity. */
  async health(): Promise<HealthResponse> {
    const resp = await this.rawFetch("/health", { method: "GET" });
    return this.parseOrThrow<HealthResponse>(resp);
  }

  private async rawFetch(path: string, init: RequestInit): Promise<Response> {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), this.timeoutMs);
    try {
      return await this.fetchFn(`${this.baseUrl}${path}`, {
        ...init,
        signal: controller.signal,
      });
    } finally {
      clearTimeout(timer);
    }
  }

  private async safeJson(resp: Response): Promise<Record<string, unknown>> {
    try {
      const parsed = await resp.json();
      return typeof parsed === "object" && parsed !== null
        ? (parsed as Record<string, unknown>)
        : {};
    } catch {
      return {};
    }
  }

  private async parseOrThrow<T>(resp: Response): Promise<T> {
    const data = await this.safeJson(resp);
    if (!resp.ok) {
      throw new ProofGateError(
        String(data.detail ?? data.message ?? `ProofGate HTTP ${resp.status}`),
        {
          httpStatus: resp.status,
          errorCode: String(data.error_code ?? "PG_HTTP_ERROR"),
          violations: Array.isArray(data.violations) ? (data.violations as RuleViolation[]) : [],
        }
      );
    }
    return data as T;
  }
}
