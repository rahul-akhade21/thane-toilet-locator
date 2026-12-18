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
