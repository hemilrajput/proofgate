"""Model-agnostic LLM repair provider protocol and adapters.

ProofGate never locks users to one LLM vendor. The core contract is the
``LLMProvider`` protocol; vendor adapters are lazy-imported so an unused
vendor SDK is never a hard requirement. All adapters return the same
``RepairLLMResult`` shape and never self-certify — VerifierEngine remains
the sole authority on whether a repair passed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable


@dataclass(frozen=True, slots=True)
class RepairLLMResult:
    """Outcome of a single LLM repair attempt."""

    patched_payload: dict[str, Any] | str
    prompt_tokens: int
    completion_tokens: int
    model_name: str


@runtime_checkable
class LLMProvider(Protocol):
    """Minimal async interface any LLM vendor can implement.

    Supported vendors: OpenAI GPT, Azure, vLLM, Groq, Ollama
    (OpenAICompatibleProvider), Anthropic Claude, Google Gemini.
    """

    async def repair_nodes(
        self,
        *,
        broken_nodes: list[Any],
        ground_truth_slice: dict[str, Any],
        current_payload: dict[str, Any] | str,
        output_format: Literal["json", "markdown"],
    ) -> RepairLLMResult:
        """Propose a patched payload for only the failing claim nodes.

        Returns structured JSON node patches (or a full Markdown string)
        wrapped in explicit boundary tags. Re-verification decides pass/fail.
        """
        ...


# ---------------------------------------------------------------------- #
# Optional vendor adapters (lazy imports)
# ---------------------------------------------------------------------- #


class OpenAICompatibleProvider:
    """OpenAI GPT, Azure, vLLM, Groq, and local Ollama via ``base_url``."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str = "gpt-4o-mini",
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url
        self._model = model

    async def repair_nodes(
        self,
        *,
        broken_nodes: list[Any],
        ground_truth_slice: dict[str, Any],
        current_payload: dict[str, Any] | str,
        output_format: Literal["json", "markdown"],
    ) -> RepairLLMResult:
        from openai import AsyncOpenAI  # lazy import

        client = AsyncOpenAI(api_key=self._api_key, base_url=self._base_url)
        prompt = self._build_prompt(
            broken_nodes, ground_truth_slice, current_payload, output_format
        )
        response = await client.chat.completions.create(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
            temperature=0,
        )
        text = response.choices[0].message.content or "{}"
        usage = getattr(response, "usage", None)
        return RepairLLMResult(
            patched_payload=self._extract_patch(text, output_format),
            prompt_tokens=getattr(usage, "prompt_tokens", 0) if usage else 0,
            completion_tokens=getattr(usage, "completion_tokens", 0) if usage else 0,
            model_name=self._model,
        )

    @staticmethod
    def _describe_violation(node: Any) -> str:
        """Render one violation as a bounded, actionable prompt line.

        Values are truncated so AI-generated content cannot balloon the
        prompt or smuggle long instructions past the payload boundary.
        """
        invariant = getattr(node, "invariant_id", None) or str(node)
        path = getattr(node, "claim_path", "")
        claimed = getattr(node, "claimed_value", None)
        expected = getattr(node, "expected_value", None)
        message = getattr(node, "message", "")
        parts = [f"invariant={invariant}", f"claim_path={path}"]
        if claimed is not None:
            parts.append(f"claimed={str(claimed)[:120]}")
        if expected is not None:
            parts.append(f"expected={str(expected)[:120]}")
        if message:
            parts.append(f"message={str(message)[:200]}")
        return "- " + ", ".join(parts)

    @staticmethod
    def _build_prompt(
        broken_nodes: list[Any],
        ground_truth_slice: dict[str, Any],
        current_payload: dict[str, Any] | str,
        output_format: Literal["json", "markdown"],
    ) -> str:
        # Wrap payload in explicit boundary tags to limit prompt injection
        # surface; the repair call returns structured patches only.
        payload_repr = (
            current_payload
            if isinstance(current_payload, str)
            else json.dumps(current_payload, indent=2)
        )
        node_lines = "\n".join(
            OpenAICompatibleProvider._describe_violation(n) for n in broken_nodes
        )
        return (
            "You are a surgical repair assistant. Fix ONLY the failing fields below.\n"
            "Return valid JSON patches keyed by claim_path. Do not invent fields.\n"
            f"Ground truth slice: {ground_truth_slice}\n"
            f"Failing nodes:\n{node_lines}\n"
            f"Current payload (bounded): <<PAYLOAD>>\n{payload_repr}\n<<PAYLOAD>>\n"
            f"Output format: {output_format}"
        )

    @staticmethod
    def _extract_patch(text: str, output_format: Literal["json", "markdown"]) -> Any:
        if output_format == "markdown":
            return text
        try:
            return json.loads(text)
        except (json.JSONDecodeError, ValueError):
            # Best-effort: extract the first JSON object block.
            start = text.find("{")
            end = text.rfind("}")
            if start != -1 and end != -1 and end > start:
                try:
                    return json.loads(text[start : end + 1])
                except (json.JSONDecodeError, ValueError):
                    return {"raw": text}
            return {"raw": text}


class AnthropicProvider:
    """Anthropic Claude adapter."""

    def __init__(self, *, api_key: str | None = None, model: str = "claude-3-haiku-20240307") -> None:
        self._api_key = api_key
        self._model = model

    async def repair_nodes(
        self,
        *,
        broken_nodes: list[Any],
        ground_truth_slice: dict[str, Any],
        current_payload: dict[str, Any] | str,
        output_format: Literal["json", "markdown"],
    ) -> RepairLLMResult:
        from anthropic import AsyncAnthropic  # lazy import

        client = AsyncAnthropic(api_key=self._api_key)
        prompt = OpenAICompatibleProvider._build_prompt(
            broken_nodes, ground_truth_slice, current_payload, output_format
        )
        response = await client.messages.create(
            model=self._model,
            max_tokens=1024,
            temperature=0,
            messages=[{"role": "user", "content": prompt}],
        )
        text = "".join(
            block.text for block in response.content if getattr(block, "text", None)
        )
        usage = getattr(response, "usage", None)
        return RepairLLMResult(
            patched_payload=OpenAICompatibleProvider._extract_patch(text, output_format),
            prompt_tokens=getattr(usage, "input_tokens", 0) if usage else 0,
            completion_tokens=getattr(usage, "output_tokens", 0) if usage else 0,
            model_name=self._model,
        )


class GeminiProvider:
    """Google Gemini adapter."""

    def __init__(self, *, api_key: str | None = None, model: str = "gemini-1.5-flash") -> None:
        self._api_key = api_key
        self._model = model

    async def repair_nodes(
        self,
        *,
        broken_nodes: list[Any],
        ground_truth_slice: dict[str, Any],
        current_payload: dict[str, Any] | str,
        output_format: Literal["json", "markdown"],
    ) -> RepairLLMResult:
        import google.generativeai as genai  # lazy import

        genai.configure(api_key=self._api_key)
        model = genai.GenerativeModel(self._model)
        prompt = OpenAICompatibleProvider._build_prompt(
            broken_nodes, ground_truth_slice, current_payload, output_format
        )
        response = await model.generate_content_async(prompt)
        text = response.text or "{}"
        return RepairLLMResult(
            patched_payload=OpenAICompatibleProvider._extract_patch(text, output_format),
            prompt_tokens=0,
            completion_tokens=0,
            model_name=self._model,
        )


RepairResult = RepairLLMResult
"""Alias for ``RepairLLMResult`` kept for backward-compatible public API."""


class FakeRepairProvider:
    """Deterministic test adapter — returns a configurable patch or the same broken payload."""

    def __init__(
        self,
        *,
        patch: dict[str, Any] | str | None = None,
        always_fail: bool = False,
        model_name: str = "fake-repair-provider",
    ) -> None:
        self._patch = patch
        self._always_fail = always_fail
        self._model_name = model_name
        self.calls: list[dict[str, Any]] = []

    async def repair_nodes(
        self,
        *,
        broken_nodes: list[Any],
        ground_truth_slice: dict[str, Any],
        current_payload: dict[str, Any] | str,
        output_format: Literal["json", "markdown"],
    ) -> RepairLLMResult:
        self.calls.append(
            {
                "broken_nodes": [getattr(n, "invariant_id", str(n)) for n in broken_nodes],
                "ground_truth_slice": ground_truth_slice,
                "output_format": output_format,
            }
        )
        if self._always_fail:
            # Return the payload unchanged so re-verification still fails.
            return RepairLLMResult(
                patched_payload=current_payload,
                prompt_tokens=0,
                completion_tokens=0,
                model_name=self._model_name,
            )
        patch = self._patch if self._patch is not None else {}
        return RepairLLMResult(
            patched_payload=patch,
            prompt_tokens=1,
            completion_tokens=1,
            model_name=self._model_name,
        )
