"""Offline evaluator for ProofGate's 120-case synthetic benchmark suite."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from proofgate import AIOutputInput, VerifyRequest, load_policy, verify  # noqa: E402
from proofgate.graph.builder import canonical_json  # noqa: E402


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return ordered[idx]


def _load_cases(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def _optional_llm_judge(
    cases: list[dict[str, Any]],
    *,
    provider: str,
    model: str,
    limit: int,
) -> dict[str, Any]:
    """Optional side-by-side LLM-as-a-Judge run when user explicitly passes credentials."""
    subset = cases[:limit]
    latencies: list[float] = []
    caught = 0
    mutated = 0
    clean_fp = 0
    clean_total = 0

    prompt_tpl = (
        "Reply ONLY with PASS or FAIL. Does the ai_output match source_data math, "
        "variance, non-negativity, and cited entity IDs without hallucinations?\n"
        "source_data={src}\nai_output={out}"
    )

    async with httpx.AsyncClient(timeout=30.0) as client:
        for case in subset:
            prompt = prompt_tpl.format(
                src=canonical_json(case["source_data"]),
                out=canonical_json(case["ai_output"]["payload"]),
            )
            t0 = time.perf_counter_ns()
            verdict = "FAIL"
            if provider == "openai":
                key = os.environ["OPENAI_API_KEY"]
                r = await client.post(
                    "https://api.openai.com/v1/chat/completions",
                    headers={"Authorization": f"Bearer {key}"},
                    json={"model": model, "temperature": 0, "messages": [{"role": "user", "content": prompt}]},
                )
                r.raise_for_status()
                verdict = r.json()["choices"][0]["message"]["content"].strip().upper()
            elif provider == "anthropic":
                key = os.environ["ANTHROPIC_API_KEY"]
                r = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                    json={"model": model, "max_tokens": 16, "temperature": 0, "messages": [{"role": "user", "content": prompt}]},
                )
                r.raise_for_status()
                verdict = r.json()["content"][0]["text"].strip().upper()
            elif provider == "gemini":
                key = os.environ["GEMINI_API_KEY"]
                r = await client.post(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    headers={"x-goog-api-key": key},
                    json={"contents": [{"parts": [{"text": prompt}]}], "generationConfig": {"temperature": 0}},
                )
                r.raise_for_status()
                verdict = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip().upper()
            else:
                raise ValueError(f"Unsupported judge provider: {provider}")

            latencies.append((time.perf_counter_ns() - t0) / 1_000_000)
            predicted_fail = "FAIL" in verdict
            if case["has_violation"]:
                mutated += 1
                if predicted_fail:
                    caught += 1
            else:
                clean_total += 1
                if predicted_fail:
                    clean_fp += 1

    return {
        "provider": f"{provider}/{model}",
        "cases": len(subset),
        "recall_pct": round((caught / mutated) * 100.0, 2) if mutated else 0.0,
        "fp_pct": round((clean_fp / clean_total) * 100.0, 2) if clean_total else 0.0,
        "p95_ms": round(_percentile(latencies, 95.0), 2),
    }


def evaluate(dataset_path: Path, policy_path: Path) -> dict[str, Any]:
    cases = _load_cases(dataset_path)
    policy = load_policy(policy_path)

    latencies_ms: list[float] = []
    per_category: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "correct": 0})
    mutated_total = 0
    mutated_caught = 0
    clean_total = 0
    clean_fp = 0
    deterministic_matches = 0

    for case in cases:
        req = VerifyRequest(
            request_id=case["case_id"],
            policy_id=policy.policy_name,
            source_data=case["source_data"],
            ai_output=AIOutputInput(format=case["ai_output"]["format"], payload=case["ai_output"]["payload"]),
        )

        t0 = time.perf_counter_ns()
        r1 = verify(req, policy)
        elapsed_ms = (time.perf_counter_ns() - t0) / 1_000_000
        r2 = verify(req, policy)
        latencies_ms.append(elapsed_ms)

        v_codes_1 = [(v.invariant_id, v.error_code.value) for v in r1.violations]
        v_codes_2 = [(v.invariant_id, v.error_code.value) for v in r2.violations]
        if r1.idempotency_key == r2.idempotency_key and v_codes_1 == v_codes_2:
            deterministic_matches += 1

        cat = case["category"]
        per_category[cat]["total"] += 1
        found_invariants = {v.invariant_id for v in r1.violations}

        if case["has_violation"]:
            mutated_total += 1
            if case["expected_invariant"] in found_invariants:
                mutated_caught += 1
                per_category[cat]["correct"] += 1
        else:
            clean_total += 1
            if found_invariants:
                clean_fp += 1
            else:
                per_category[cat]["correct"] += 1

    recall = round((mutated_caught / mutated_total) * 100.0, 2) if mutated_total else 0.0
    fp_rate = round((clean_fp / clean_total) * 100.0, 2) if clean_total else 0.0
    determinism = round((deterministic_matches / len(cases)) * 100.0, 2) if cases else 0.0

    return {
        "total_cases": len(cases),
        "mutated_total": mutated_total,
        "mutated_caught": mutated_caught,
        "clean_total": clean_total,
        "clean_fp": clean_fp,
        "recall_pct": recall,
        "fp_pct": fp_rate,
        "determinism_pct": determinism,
        "mean_ms": round(statistics.mean(latencies_ms), 3) if latencies_ms else 0.0,
        "p50_ms": round(_percentile(latencies_ms, 50.0), 3),
        "p95_ms": round(_percentile(latencies_ms, 95.0), 3),
        "per_category": dict(per_category),
    }


def render_markdown(metrics: dict[str, Any], judge_metrics: dict[str, Any] | None = None) -> str:
    lines = [
        "# ProofGate Benchmark Results (`dataset_v1`)",
        "",
        "Measured offline on the deterministic 120-case synthetic dataset (`seed=2026`).",
        "",
        "## Summary Metrics",
        "",
        "| Metric | ProofGate Core |",
        "|---|---|",
        f"| Total Cases | {metrics['total_cases']} |",
        f"| Scoped Hallucination Recall | {metrics['recall_pct']:.2f}% ({metrics['mutated_caught']}/{metrics['mutated_total']}) |",
        f"| Clean Baseline False Positives | {metrics['fp_pct']:.2f}% ({metrics['clean_fp']}/{metrics['clean_total']}) |",
        f"| Determinism (2-run identical receipts) | {metrics['determinism_pct']:.2f}% |",
        f"| Mean Latency | {metrics['mean_ms']:.3f} ms |",
        f"| P50 Latency | {metrics['p50_ms']:.3f} ms |",
        f"| P95 Latency | {metrics['p95_ms']:.3f} ms |",
        "",
        "## Category Breakdown",
        "",
        "| Category | Total | Exact Match | Accuracy |",
        "|---|---|---|---|",
    ]
    for cat, stats in metrics["per_category"].items():
        acc = (stats["correct"] / stats["total"]) * 100.0 if stats["total"] else 0.0
        lines.append(f"| `{cat}` | {stats['total']} | {stats['correct']} | {acc:.2f}% |")

    if judge_metrics is not None:
        lines.extend(
            [
                "",
                "## Optional LLM-as-a-Judge Comparison",
                "",
                "| System | Cases | Recall | False Positives | P95 Latency |",
                "|---|---|---|---|---|",
                f"| ProofGate Core | {metrics['total_cases']} | {metrics['recall_pct']:.2f}% | {metrics['fp_pct']:.2f}% | {metrics['p95_ms']:.3f} ms |",
                f"| {judge_metrics['provider']} | {judge_metrics['cases']} | {judge_metrics['recall_pct']:.2f}% | {judge_metrics['fp_pct']:.2f}% | {judge_metrics['p95_ms']:.2f} ms |",
            ]
        )

    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run ProofGate synthetic benchmark evaluation")
    parser.add_argument("--dataset", default=str(Path(__file__).resolve().parent / "dataset_v1.jsonl"))
    parser.add_argument("--policy", default=str(ROOT_DIR / "config" / "default_policies.yaml"))
    parser.add_argument("--output", default=str(Path(__file__).resolve().parent / "RESULTS.md"))
    parser.add_argument("--verify-thresholds", action="store_true")
    parser.add_argument("--judge-provider", choices=["openai", "anthropic", "gemini"], default=None)
    parser.add_argument("--judge-model", default="gpt-4o-mini")
    parser.add_argument("--judge-limit", type=int, default=30)
    args = parser.parse_args()

    metrics = evaluate(Path(args.dataset), Path(args.policy))
    judge_metrics = None
    if args.judge_provider:
        cases = _load_cases(Path(args.dataset))
        judge_metrics = asyncio.run(
            _optional_llm_judge(
                cases,
                provider=args.judge_provider,
                model=args.judge_model,
                limit=args.judge_limit,
            )
        )

    report = render_markdown(metrics, judge_metrics)
    Path(args.output).write_text(report, encoding="utf-8")
    print(report)

    if args.verify_thresholds:
        assert metrics["recall_pct"] == 100.0, f"Expected 100% recall, got {metrics['recall_pct']}"
        assert metrics["fp_pct"] == 0.0, f"Expected 0% false positives, got {metrics['fp_pct']}"
        assert metrics["determinism_pct"] == 100.0
        assert metrics["p95_ms"] < 15.0, f"Expected P95 < 15ms, got {metrics['p95_ms']}"

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
