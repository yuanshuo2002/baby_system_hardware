from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ApiServerConfig:
    database_url: str = ""
    jwt_secret: str = "baby-agent-dev-secret"
    require_auth: bool = False
    page_size: int = 20

    @classmethod
    def from_env(cls) -> "ApiServerConfig":
        return cls(
            database_url=os.getenv("BABY_API_DATABASE_URL", "").strip(),
            jwt_secret=os.getenv("BABY_API_JWT_SECRET", "baby-agent-dev-secret"),
            require_auth=os.getenv("BABY_API_REQUIRE_AUTH", "0").strip().lower() in {"1", "true", "yes"},
            page_size=max(1, min(100, int(os.getenv("BABY_API_PAGE_SIZE", "20")))),
        )
