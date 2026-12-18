"""Settings loaded from environment variables (and an optional .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.split(" #", 1)[0].strip()  # allow trailing "  # comment"
        if "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_dotenv(ROOT / ".env")


def _f(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


def _bool(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    database_url: str = os.environ.get("DATABASE_URL", f"sqlite:///{ROOT / 'data' / 'thane_toilets.db'}")
    rating_prior_mean: float = _f("RATING_PRIOR_MEAN", 3.0)
    rating_prior_weight: float = _f("RATING_PRIOR_WEIGHT", 2.0)
    rating_half_life_days: float = _f("RATING_HALF_LIFE_DAYS", 90)
    fee_half_life_days: float = _f("FEE_HALF_LIFE_DAYS", 60)
    fee_consensus_threshold: float = _f("FEE_CONSENSUS_THRESHOLD", 0.65)
    ip_hash_salt: str = os.environ.get("IP_HASH_SALT", "dev-salt-change-me")
    rate_limit_max: int = int(_f("RATE_LIMIT_MAX", 5))
    rate_limit_window_s: int = int(_f("RATE_LIMIT_WINDOW_S", 600))
    review_cooldown_hours: float = _f("REVIEW_COOLDOWN_HOURS", 24)
    min_form_seconds: float = _f("MIN_FORM_SECONDS", 2)
    near_toilet_m: float = _f("NEAR_TOILET_M", 300)
    trust_proxy_headers: bool = _bool("TRUST_PROXY_HEADERS", False)
    cors_origins: list[str] = field(
        default_factory=lambda: [o.strip() for o in os.environ.get("CORS_ORIGINS", "*").split(",")]
    )
    # Raster tiles. OSM's own tile server has a strict usage policy (fine for an MVP,
    # not for heavy traffic). OpenFreeMap is free vector tiles; see README to switch.
    tile_url: str = os.environ.get("TILE_URL", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
    seed_csv: str = os.environ.get("SEED_CSV", "")
    tile_attribution: str = os.environ.get(
        "TILE_ATTRIBUTION", '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors')


settings = Settings()
