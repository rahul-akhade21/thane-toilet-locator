#!/usr/bin/env python3
"""Load a seed CSV (from fetch_osm.py, merge_csv.py or make_demo_seed.py) into the
database named by DATABASE_URL. Upserts by source_key, so re-running is safe.

    python scripts/load_db.py data/seed/toilets_merged.csv
    python scripts/load_db.py data/seed/demo_toilets.csv --demo-reviews
    python scripts/load_db.py data/seed/toilets_merged.csv --deactivate-missing
"""
from __future__ import annotations

import argparse
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import settings  # noqa: E402
from app.db import SQLiteRepo, make_repo  # noqa: E402

from app.seed import read_csv, upsert  # noqa: E402


def add_demo_reviews(repo, ids: list[int], seed: int = 7) -> int:
    """Synthetic, back-dated reviews so the rating engine has something to show.
    Only ever run this on demo data."""
    rnd = random.Random(seed)
    now = datetime.now(timezone.utc)
    reviews, fees = [], []
    for tid in ids:
        quality = rnd.choice([1.8, 2.5, 3.2, 3.8, 4.4])
        for k in range(rnd.choice([0, 0, 1, 2, 4, 7, 12])):
            age = timedelta(days=rnd.uniform(0, 400))
            rating = max(1, min(5, round(rnd.gauss(quality, 0.8))))
            reviews.append((tid, rating, f"demo-{tid}-{k}", rnd.random() < 0.7, now - age))
        for k in range(rnd.choice([0, 1, 2, 3])):
            is_free = rnd.random() < 0.5
            fees.append((tid, is_free, None if is_free else rnd.choice([2, 5, 5, 10]), f"demo-{tid}-f{k}",
                         True, now - timedelta(days=rnd.uniform(0, 200))))
    if isinstance(repo, SQLiteRepo):
        conn = repo._conn()
        fmt = lambda d: d.strftime("%Y-%m-%dT%H:%M:%SZ")  # noqa: E731
        with conn:
            conn.executemany("INSERT INTO toilet_reviews (toilet_id, rating, reporter_hash, near_toilet, created_at) "
                             "VALUES (?, ?, ?, ?, ?)", [(a, b, c, int(d), fmt(e)) for a, b, c, d, e in reviews])
            conn.executemany("INSERT INTO fee_reports (toilet_id, is_free, fee_amount_inr, reporter_hash, near_toilet, "
                             "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                             [(a, int(b), c, d, int(e), fmt(f)) for a, b, c, d, e, f in fees])
    else:
        with repo._c() as conn, conn.transaction(), conn.cursor() as cur:
            cur.executemany("INSERT INTO toilet_reviews (toilet_id, rating, reporter_hash, near_toilet, created_at) "
                            "VALUES (%s, %s, %s, %s, %s)", reviews)
            cur.executemany("INSERT INTO fee_reports (toilet_id, is_free, fee_amount_inr, reporter_hash, near_toilet, "
                            "created_at) VALUES (%s, %s, %s, %s, %s, %s)", fees)
    return len(reviews)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("csv", help="seed CSV")
    ap.add_argument("--deactivate-missing", action="store_true",
                    help="mark toilets not in this CSV as inactive (keeps their reviews)")
    ap.add_argument("--demo-reviews", action="store_true", help="add synthetic reviews (demo data only)")
    args = ap.parse_args()

    rows = read_csv(args.csv)
    if not rows:
        sys.exit("CSV has no rows")
    repo = make_repo()
    ids = upsert(repo, rows, args.deactivate_missing)
    print(f"Upserted {len(rows)} toilets into {settings.database_url.split('@')[-1]}")
    if args.demo_reviews:
        if any(r["source"] != "demo" for r in rows):
            sys.exit("Refusing --demo-reviews: CSV contains non-demo rows")
        print(f"Added {add_demo_reviews(repo, ids)} synthetic demo reviews")
    print(repo.summary())


if __name__ == "__main__":
    main()
