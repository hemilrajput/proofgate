"""ProofGate: Deterministic AI Output Verification & Audit Proof Engine."""

from proofgate.errors import (
    PolicySecurityError,
    PolicySyntaxError,
    ProofGateError,
    VerificationEvaluationError,
)
from proofgate.extractor import ExtractedMarkdownClaims, MarkdownClaimExtractor
from proofgate.graph.builder import FactGraph, FactGraphBuilder
from proofgate.models import (
    AIOutputInput,
    CheckType,
    ErrorCode,
    InvariantRule,
    RepairConfig,
    RuleViolation,
    Severity,
    VerificationPolicy,
    VerificationStatus,
    VerificationSummary,
    VerifyRequest,
    VerifyResponse,
)
from proofgate.repair import (
    AnthropicProvider,
    FakeRepairProvider,
    GeminiProvider,
    LLMProvider,
    OpenAICompatibleProvider,
    RepairLLMResult,
    RepairResult,
    SurgicalRepairGraph,
)
from proofgate.verifier import (
    SafeASTEvaluator,
    VerifierEngine,
    load_policy,
    load_policy_from_dict,
    verify,
)

__version__ = "0.1.0"

__all__ = [
    "AIOutputInput",
    "AnthropicProvider",
    "CheckType",
    "ErrorCode",
    "ExtractedMarkdownClaims",
    "FactGraph",
    "FactGraphBuilder",
    "FakeRepairProvider",
    "GeminiProvider",
    "InvariantRule",
    "LLMProvider",
    "MarkdownClaimExtractor",
    "OpenAICompatibleProvider",
    "PolicySecurityError",
    "PolicySyntaxError",
    "ProofGateError",
    "RepairConfig",
    "RepairLLMResult",
    "RepairResult",
    "RuleViolation",
    "SafeASTEvaluator",
    "Severity",
    "SurgicalRepairGraph",
    "VerificationEvaluationError",
    "VerificationPolicy",
    "VerificationStatus",
    "VerificationSummary",
    "VerifierEngine",
    "VerifyRequest",
    "VerifyResponse",
    "__version__",
    "load_policy",
    "load_policy_from_dict",
    "verify",
]
