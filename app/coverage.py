"""Service area: Mumbai (BMC) + Thane (TMC incl. Kalwa, Mumbra, Diva).

A bounding box plus a few cut-out boxes for neighbouring cities that the box
would otherwise catch. Boundaries are approximate (a few hundred metres).
"""
from __future__ import annotations

import os

# south, west, north, east
BBOX = os.environ.get("COVERAGE_BBOX", "18.89,72.77,19.30,73.07")
EXCLUDE = {
    "Mira-Bhayander": (19.262, 72.77, 19.30, 72.925),
    "Navi Mumbai": (18.89, 72.975, 19.165, 73.07),
    "JNPT / Uran / Elephanta": (18.89, 72.93, 19.0, 73.07),
}


def _box(spec: str) -> tuple[float, float, float, float]:
    s, w, n, e = (float(x) for x in spec.split(","))
    return s, w, n, e


def in_bbox(lat: float, lng: float, bbox: str = BBOX) -> bool:
    s, w, n, e = _box(bbox)
    return s <= lat <= n and w <= lng <= e


def excluded_by(lat: float, lng: float) -> str | None:
    for name, (s, w, n, e) in EXCLUDE.items():
        if s <= lat <= n and w <= lng <= e:
            return name
    return None


def in_coverage(lat: float, lng: float, bbox: str = BBOX) -> bool:
    return in_bbox(lat, lng, bbox) and excluded_by(lat, lng) is None


# The same rule as city_of() below, as SQL that runs on both SQLite and PostgreSQL
# ("t" is the toilets table). tests/test_api.py checks that the two agree.
IS_THANE_SQL = ("(t.source = 'smart_city' OR (t.source <> 'opencity' AND "
                "((t.lat >= 19.18 AND t.lng >= 72.93) OR (t.lat >= 19.165 AND t.lng >= 72.985))))")


def city_of(lat: float, lng: float, source: str | None = None) -> str:
    """Best-effort Mumbai vs Thane label (the city boundary is approximated, ~0.5 km).

    BMC rows are Mumbai and Thane Smart City rows are Thane by definition. Otherwise
    Thane = north of the Mulund/Thane line (~19.18 N) east of Sanjay Gandhi National
    Park (72.93 E), or east of Thane creek (Kalwa, Mumbra, Diva)."""
    if source == "opencity":
        return "Mumbai"
    if source == "smart_city":
        return "Thane"
    if (lat >= 19.18 and lng >= 72.93) or (lat >= 19.165 and lng >= 72.985):
        return "Thane"
    return "Mumbai"
