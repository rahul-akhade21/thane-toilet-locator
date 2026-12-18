#!/usr/bin/env python3
"""Generate a clearly-labelled DEMO seed (fake toilets scattered around Thane
localities) so the app can be tried before real data is fetched/verified.

Every row has source='demo' and a name starting with 'DEMO'; the app shows a
"Demo data" banner while any demo rows exist. Never ship these to users.

    python scripts/make_demo_seed.py && python scripts/load_db.py data/seed/demo_toilets.csv --demo-reviews
"""
from __future__ import annotations

import math
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from app.localities import LOCALITIES  # noqa: E402
from fetch_osm import write_outputs  # noqa: E402

TYPES = ["public", "pay_and_use", "community", "she_toilet", "amenity:fuel", "railway:station"]


def main(per_locality: int = 3, seed: int = 42) -> None:
    rnd = random.Random(seed)
    rows, n = [], 0
    for loc in LOCALITIES:
        for _ in range(per_locality):
            n += 1
            r, theta = rnd.uniform(80, 1100), rnd.uniform(0, 2 * math.pi)
            lat = loc["lat"] + (r * math.cos(theta)) / 111_320
            lng = loc["lng"] + (r * math.sin(theta)) / (111_320 * math.cos(math.radians(loc["lat"])))
            ftype = rnd.choice(TYPES)
            pink = ftype == "she_toilet"
            fee = rnd.choice(["free", "paid", "paid", "unknown"])
            rows.append({
                "source_key": f"demo:{n}", "source": "demo", "osm_id": None,
                "name": f"DEMO {'She toilet' if pink else 'Toilet'} #{n} ({loc['name']})",
                "lat": round(lat, 6), "lng": round(lng, 6), "coord_status": "osm", "ward": None, "locality": loc["name"],
                "facility_type": ftype, "fee": {"free": "no", "paid": "yes"}.get(fee, "unknown"), "charge": None,
                "fee_status": fee,
                "fee_amount_inr": rnd.choice([2, 5, 5, 10]) if fee == "paid" else None,
                "access": "public" if not ftype.startswith(("amenity", "railway")) else "customers",
                "wheelchair": rnd.choice(["yes", "limited", "no", "unknown", "unknown"]),
                "female": True if pink else rnd.choice([True, True, None]),
                "male": False if pink else rnd.choice([True, None]),
                "unisex": None if pink else rnd.choice([True, None, None]),
                "is_pink": pink, "changing_table": rnd.choice([True, None, None]),
                "drinking_water": rnd.choice([True, False, None]), "shower": rnd.choice([True, None, None, None]),
                "opening_hours": rnd.choice(["24/7", "06:00-22:00", None]),
                "is_24x7": False, "operator": None, "verified_by": None, "verified_on": None,
                "source_ref": "synthetic demo data",
            })
            rows[-1]["is_24x7"] = rows[-1]["opening_hours"] == "24/7"
    csv_path, _ = write_outputs(rows, ROOT / "data" / "seed", "demo_toilets")
    print(f"Wrote {len(rows)} DEMO rows to {csv_path}")


if __name__ == "__main__":
    main()
