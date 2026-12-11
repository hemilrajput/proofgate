# ProofGate Phase Playbooks

This directory holds the detailed engineering blueprints and acceptance criteria for every major ProofGate milestone.

---

## Phase Matrix

| Phase | Playbook | Status | Scope Summary |
|---|---|---|---|
| **Phase 0** | [04_ROADMAP.md](../04_ROADMAP.md) | **Done** | Repo scaffolding, architecture, spec, security & ledger design |
| **Phase 1** | [04_ROADMAP.md](../04_ROADMAP.md) | **Done** | Pure zero-LLM core (`models.py`, `FactGraphBuilder`, `SafeASTEvaluator`, `VerifierEngine`) |
| **Phase 2** | [PHASE_2_LEDGER_API.md](PHASE_2_LEDGER_API.md) | **Done** | FastAPI service, Redis `NX PX` mutex + cache, PostgreSQL audit ledger, Docker Compose |
| **Phase 3** | [PHASE_3_EXTRACTOR_REPAIR.md](PHASE_3_EXTRACTOR_REPAIR.md) | **Done** | Markdown Claim Extractor, Model-Agnostic `LLMProvider` (OpenAI/Ollama, Claude, Gemini), Surgical Repair |
| **Phase 4** | [PHASE_4_SDK_CLI_BENCHMARKS.md](PHASE_4_SDK_CLI_BENCHMARKS.md) | **Done** | CLI (`proofgate`), TypeScript SDK (`@proofgate/sdk`), 220-case synthetic benchmark suite |
| **Phase 5** | [PHASE_5_LAUNCH.md](PHASE_5_LAUNCH.md) | **Done** | GitHub Actions CI (`6/6` passing), 10s interactive demo, public launch docs |
