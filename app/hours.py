"""Tiny OSM opening_hours evaluator for the "Open now" filter.

Supports the forms seen on toilets in practice:
  24/7 | 06:00-22:00 | Mo-Sa 06:00-22:00; Su off | Mo-Fr 08:00-12:00,14:00-20:00
  22:00-02:00 (past midnight) | Mo,We,Fr 09:00-17:00 | "sunrise-sunset" -> unknown
  22:00-26:00 (OSM's extended hours) is the same as 22:00-02:00
Impossible times such as 25:00-26:00 or 09:75-10:00 are treated as unknown.
Later rules override earlier ones for the days they name (OSM semantics).
Returns True / False, or None when the string can't be understood (shown as
"hours unknown"). web/app.js contains the same logic for live client filtering.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
DAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]
DAY_TOKEN = re.compile(r"^(Mo|Tu|We|Th|Fr|Sa|Su)(-(Mo|Tu|We|Th|Fr|Sa|Su))?$")
TIME_RANGE = re.compile(r"^(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})\+?$")


def _days(spec: str) -> set[int] | None:
    out: set[int] = set()
    for part in spec.split(","):
        m = DAY_TOKEN.match(part.strip())
        if not m:
            return None
        a = DAYS.index(m.group(1))
        b = DAYS.index(m.group(3)) if m.group(3) else a
        i = a
        while True:
            out.add(i)
            if i == b:
                break
            i = (i + 1) % 7
    return out


def _ranges(spec: str) -> list[tuple[int, int]] | None:
    out = []
    for part in spec.split(","):
        m = TIME_RANGE.match(part.strip())
        if not m:
            return None
        h1, m1, h2, m2 = map(int, m.groups())
        start, end = h1 * 60 + m1, h2 * 60 + m2
        if m1 > 59 or m2 > 59 or start >= 1440:
            return None
        if end > 1440:  # extended hours: 22:00-26:00 means 22:00-02:00
            end -= 1440
            if end > start:
                return None
        out.append((start, end))
    return out


def parse(oh: str) -> dict[int, list[tuple[int, int]]] | None:
    """-> {weekday: [(start_min, end_min), ...]} or None if unsupported."""
    oh = (oh or "").strip()
    if not oh:
        return None
    if oh == "24/7":
        return {d: [(0, 1440)] for d in range(7)}
    week: dict[int, list[tuple[int, int]]] = {}
    for rule in filter(None, (r.strip() for r in oh.split(";"))):
        parts = rule.split(None, 1)
        if DAY_TOKEN.match(parts[0].split(",")[0]):
            days = _days(parts[0])
            rest = parts[1].strip() if len(parts) > 1 else "00:00-24:00"
        else:
            days, rest = set(range(7)), rule
        if days is None:
            return None
        if rest in ("off", "closed"):
            rng: list[tuple[int, int]] | None = []
        else:
            rng = _ranges(rest)
        if rng is None:
            return None
        for d in days:
            week[d] = rng
    return week or None


def is_open(oh: str | None, now: datetime | None = None) -> bool | None:
    week = parse(oh or "")
    if week is None:
        return None
    now = (now or datetime.now(IST)).astimezone(IST)
    d, t = now.weekday(), now.hour * 60 + now.minute
    for s, e in week.get(d, []):
        if (s <= t < e) if e > s else (t >= s):  # e <= s means past midnight
            return True
    for s, e in week.get((d - 1) % 7, []):  # yesterday's range spilling past midnight
        if e <= s and t < e:
            return True
    return False
