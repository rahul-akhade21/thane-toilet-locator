"""Cleanliness score + free/paid consensus.

Mirrors toilet_cleanliness() / toilet_fee_consensus() in db/schema_postgis.sql so
both backends rank toilets identically.

Cleanliness
    weight_i = 0.5 ** (age_days_i / half_life)  * (1.0 if near_toilet else 0.5)
    score    = (C*m + sum(w_i * r_i)) / (C + sum(w_i))
  m (prior mean) and C (prior weight, "pseudo-reviews") damp small samples, so one
  5-star review shows 3.7 rather than 5.0, and a year-old review counts ~6% of a
  fresh one.

Fee consensus
  The catalogue value (OSM/manual) is one vote (two if manually verified); every
  crowd report is a recency-weighted vote. free_share >= threshold -> 'free',
  <= 1-threshold -> 'paid', anything in between -> 'disputed'.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Optional

from .config import settings


def _age_days(ts: str | datetime, now: datetime) -> float:
    if isinstance(ts, str):
        ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return max(0.0, (now - ts).total_seconds() / 86400.0)


def decay(age_days: float, half_life: float) -> float:
    return 0.5 ** (age_days / half_life)


@dataclass
class Cleanliness:
    score: Optional[float]
    review_count: int
    effective_weight: float
    last_review_at: Optional[str]


def cleanliness(reviews: Iterable[dict], now: datetime | None = None,
                prior_mean: float | None = None, prior_weight: float | None = None,
                half_life: float | None = None) -> Cleanliness:
    """reviews: dicts with rating, created_at, near_toilet."""
    now = now or datetime.now(timezone.utc)
    m = settings.rating_prior_mean if prior_mean is None else prior_mean
    c = settings.rating_prior_weight if prior_weight is None else prior_weight
    hl = settings.rating_half_life_days if half_life is None else half_life
    sw = swr = 0.0
    n = 0
    last = None
    for r in reviews:
        w = decay(_age_days(r["created_at"], now), hl) * (1.0 if r.get("near_toilet") else 0.5)
        sw += w
        swr += w * r["rating"]
        n += 1
        ts = str(r["created_at"])
        last = ts if last is None or ts > last else last
    if n == 0:
        return Cleanliness(None, 0, 0.0, None)
    return Cleanliness(round((c * m + swr) / (c + sw), 1), n, round(sw, 2), last)


@dataclass
class FeeConsensus:
    status: str                 # free | paid | disputed | unknown
    fee_amount_inr: Optional[float]
    free_share: Optional[float]
    report_count: int
    last_report_at: Optional[str] = None


def fee_consensus(catalogue_status: str, catalogue_amount: Optional[float], verified: bool,
                  reports: Iterable[dict], now: datetime | None = None,
                  half_life: float | None = None, threshold: float | None = None) -> FeeConsensus:
    """reports: dicts with is_free, fee_amount_inr, created_at, near_toilet (any order)."""
    now = now or datetime.now(timezone.utc)
    hl = settings.fee_half_life_days if half_life is None else half_life
    th = settings.fee_consensus_threshold if threshold is None else threshold
    sw = sfree = 0.0
    if catalogue_status in ("free", "paid"):
        w = 2.0 if verified else 1.0
        sw += w
        sfree += w if catalogue_status == "free" else 0.0
    reports = sorted(reports, key=lambda r: str(r["created_at"]), reverse=True)
    latest_paid_amount = None
    for r in reports:
        w = decay(_age_days(r["created_at"], now), hl) * (1.0 if r.get("near_toilet") else 0.5)
        sw += w
        if r["is_free"]:
            sfree += w
        elif latest_paid_amount is None and r.get("fee_amount_inr") is not None:
            latest_paid_amount = float(r["fee_amount_inr"])
    if sw == 0:
        return FeeConsensus("unknown", catalogue_amount, None, 0, None)
    share = sfree / sw
    status = "free" if share >= th else "paid" if share <= 1 - th else "disputed"
    amount = latest_paid_amount if latest_paid_amount is not None else catalogue_amount
    last = str(reports[0]["created_at"]) if reports else None
    return FeeConsensus(status, amount, round(share, 2), len(reports), last)
