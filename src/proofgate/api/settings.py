"""ProofGate Phase 2 service configuration read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    """Runtime configuration. All values come from environment variables; no secrets are hardcoded."""

    database_url: str
    redis_url: str
    log_level: str
    policy_dir: Path
    max_payload_bytes: int
    pg_pool_max_size: int = 10

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database_url=os.getenv(
                "DATABASE_URL",
                "postgresql://proofgate:proofgate@localhost:5432/proofgate",
            ),
            redis_url=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
            log_level=os.getenv("LOG_LEVEL", "info"),
            policy_dir=Path(os.getenv("POLICY_DIR", "config")),
            max_payload_bytes=int(os.getenv("MAX_PAYLOAD_BYTES", str(2 * 1024 * 1024))),
            pg_pool_max_size=int(os.getenv("PG_POOL_MAX_SIZE", "10")),
        )
