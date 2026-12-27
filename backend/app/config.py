"""Application settings. Every value can be overridden with an environment variable."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("TWIGGY_DATA_DIR", str(BACKEND_DIR / "data")))


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


# Default delivery coordinates per city (city centre). Used when a user has no
# explicit address: the eval-token endpoint and new signups get the city centre.
CITY_CENTERS: dict[str, tuple[float, float]] = {
    "Bengaluru": (13.0, 77.57),
    "Mumbai": (19.07, 72.87),
    "Delhi": (28.61, 77.21),
    "Hyderabad": (17.38, 78.48),
    "Chennai": (13.08, 80.27),
    "Pune": (18.52, 73.85),
}


@dataclass(frozen=True)
class Settings:
    app_name: str = "Twiggy Genie"
    version: str = "1.0.0"
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", "sqlite:///./twiggy.db"))

    # ---- auth ----
    token_ttl_days: int = field(default_factory=lambda: _env_int("TOKEN_TTL_DAYS", 30))
    password_iterations: int = 240_000

    # ---- delivery model ----
    # ETA = prep_minutes + haversine_km / travel_speed_kmh * 60 (rounded up).
    travel_speed_kmh: float = field(default_factory=lambda: _env_float("TRAVEL_SPEED_KMH", 20.0))
    # The dataset carries no delivery charge, so the default is 0 and every
    # preview discloses that totals are dish prices only.
    delivery_fee: float = field(default_factory=lambda: _env_float("DELIVERY_FEE", 0.0))

    # ---- confirmation security ----
    preview_ttl_seconds: int = field(default_factory=lambda: _env_int("PREVIEW_TTL_SECONDS", 600))
    high_value_threshold: float = field(default_factory=lambda: _env_float("HIGH_VALUE_THRESHOLD", 2000.0))

    # ---- order simulator ----
    # Base durations (seconds at speed 1.0) between lifecycle states.
    sim_speed: float = field(default_factory=lambda: _env_float("ORDER_SIM_SPEED", 1.0))
    sim_accept_seconds: int = field(default_factory=lambda: _env_int("SIM_ACCEPT_SECONDS", 30))
    sim_prepare_seconds: int = field(default_factory=lambda: _env_int("SIM_PREPARE_SECONDS", 60))
    sim_dispatch_seconds: int = field(default_factory=lambda: _env_int("SIM_DISPATCH_SECONDS", 90))
    sim_deliver_seconds: int = field(default_factory=lambda: _env_int("SIM_DELIVER_SECONDS", 120))
    sim_worker_interval: float = field(default_factory=lambda: _env_float("SIM_WORKER_INTERVAL", 5.0))

    # ---- Sarvam ----
    sarvam_api_key: str = field(default_factory=lambda: _env("SARVAM_API_KEY", ""))
    sarvam_base_url: str = field(default_factory=lambda: _env("SARVAM_BASE_URL", "https://api.sarvam.ai"))
    sarvam_chat_model: str = field(default_factory=lambda: _env("SARVAM_CHAT_MODEL", "sarvam-105b"))
    sarvam_chat_path: str = field(default_factory=lambda: _env("SARVAM_CHAT_PATH", "/v2/chat/completions"))
    sarvam_timeout_seconds: float = field(default_factory=lambda: _env_float("SARVAM_TIMEOUT_SECONDS", 60.0))
    sarvam_max_retries: int = field(default_factory=lambda: _env_int("SARVAM_MAX_RETRIES", 2))
    agent_max_tool_rounds: int = field(default_factory=lambda: _env_int("AGENT_MAX_TOOL_ROUNDS", 8))
    agent_max_history_messages: int = field(default_factory=lambda: _env_int("AGENT_MAX_HISTORY_MESSAGES", 24))

    # ---- MCP ----
    # The Genie orchestrator is a genuine MCP client of this server.
    mcp_self_url: str = field(default_factory=lambda: _env("MCP_SELF_URL", "http://127.0.0.1:8000/mcp"))

    # ---- CORS ----
    cors_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            o.strip() for o in _env("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()
        )
    )

    @property
    def llm_enabled(self) -> bool:
        return bool(self.sarvam_api_key)


settings = Settings()
