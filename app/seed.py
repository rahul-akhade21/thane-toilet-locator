"""Seed CSV schema + idempotent upsert, shared by scripts/ and the API's startup seeding."""
from __future__ import annotations

import csv
from pathlib import Path

from .db import PostgresRepo, SQLiteRepo

CSV_FIELDS = [
    "source_key", "source", "osm_id", "name", "lat", "lng", "coord_status", "ward", "locality", "facility_type",
    "fee", "charge", "fee_status", "fee_amount_inr", "access", "wheelchair", "female", "male", "unisex", "is_pink",
    "changing_table", "drinking_water", "shower", "opening_hours", "is_24x7", "operator",
    "verified_by", "verified_on", "source_ref", "details",
]
COLS = [c for c in CSV_FIELDS if c != "fee"]  # 'fee' is the raw OSM tag; DB keeps normalised fee_status
BOOLS = {"female", "male", "unisex", "is_pink", "changing_table", "drinking_water", "shower", "is_24x7"}
NOT_NULL_BOOLS = {"is_pink", "is_24x7"}


def parse(row: dict) -> dict:
    out = {}
    for c in COLS:
        v = (row.get(c) or "").strip()
        if c in BOOLS:
            out[c] = None if v == "" else v.lower() in ("1", "true", "yes")
            if c in NOT_NULL_BOOLS and out[c] is None:
                out[c] = False
        elif c in ("lat", "lng"):
            out[c] = float(v)
        elif c == "fee_amount_inr":
            out[c] = float(v) if v else None
        else:
            out[c] = v or None
    out["fee_status"] = out["fee_status"] if out["fee_status"] in ("free", "paid") else "unknown"
    out["wheelchair"] = out["wheelchair"] if out["wheelchair"] in ("yes", "limited", "no") else "unknown"
    out["access"] = out["access"] or "unknown"
    out["coord_status"] = out["coord_status"] if out["coord_status"] in ("osm", "official", "surveyed", "placeholder") else "osm"
    return out


def upsert(repo, rows: list[dict], deactivate_missing: bool) -> list[int]:
    keys = [r["source_key"] for r in rows]
    upd = ", ".join(f"{c} = excluded.{c}" for c in COLS if c != "source_key")
    if isinstance(repo, SQLiteRepo):
        conn = repo._conn()
        ph = ", ".join("?" * len(COLS))
        with conn:
            conn.executemany(
                f"INSERT INTO toilets ({', '.join(COLS)}) VALUES ({ph}) ON CONFLICT(source_key) DO UPDATE SET "
                f"{upd}, is_active = 1, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')",
                [tuple(int(r[c]) if isinstance(r[c], bool) else r[c] for c in COLS) for r in rows])
            if deactivate_missing:
                conn.execute(f"UPDATE toilets SET is_active = 0 WHERE source_key NOT IN "
                             f"({', '.join('?' * len(keys))}) AND source <> 'user'", keys)
        return [r[0] for r in conn.execute(
            f"SELECT id FROM toilets WHERE source_key IN ({', '.join('?' * len(keys))})", keys)]
    assert isinstance(repo, PostgresRepo)
    ph = ", ".join(["%s"] * len(COLS))
    with repo._c() as conn, conn.transaction():
        conn.execute("SET LOCAL lock_timeout = '15s'")  # fail loudly rather than wait for ever
        with conn.cursor() as cur:
            cur.executemany(
                f"INSERT INTO toilets ({', '.join(COLS)}) VALUES ({ph}) ON CONFLICT (source_key) DO UPDATE SET "
                f"{upd}, is_active = TRUE, updated_at = now()",
                [tuple(r[c] for c in COLS) for r in rows])
        if deactivate_missing:
            conn.execute("UPDATE toilets SET is_active = FALSE WHERE NOT (source_key = ANY(%s)) AND source <> 'user'",
                         (keys,))
        return [r["id"] for r in conn.execute("SELECT id FROM toilets WHERE source_key = ANY(%s)", (keys,))]


def read_csv(path: str | Path) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        return [parse(r) for r in csv.DictReader(f)]
