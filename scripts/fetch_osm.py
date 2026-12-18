#!/usr/bin/env python3
"""Fetch public toilets in Thane from OpenStreetMap (Overpass API) and write a
clean seed file as GeoJSON + CSV.

    python scripts/fetch_osm.py                       # Mumbai + Thane (app/coverage.py)
    python scripts/fetch_osm.py --bbox 19.16,72.93,19.27,73.05 --include-private   # e.g. Thane only
    python scripts/fetch_osm.py --from-file raw.json  # re-normalise a saved response

What it pulls:
  * amenity=toilets as nodes, ways and relations (`out center`, so areas become a point)
  * optional --include-host-toilets: toilets=yes on other features (fuel stations,
    malls, stations...), usually customers-only
The area defaults to Mumbai + Thane (app/coverage.py): a bounding box with Navi Mumbai,
Mira-Bhayander and Uran/JNPT cut out.

Normalised fields: fee (yes/no/unknown) + charge -> fee_status/fee_amount_inr,
access (public/customers/permissive/private/unknown), wheelchair (yes/no/limited/unknown),
female/male/unisex, changing_table, drinking_water, shower, opening_hours (+24x7 flag),
name, operator, osm_id, lat, lng.

Data © OpenStreetMap contributors, ODbL 1.0 (https://www.openstreetmap.org/copyright).
Keep that attribution visible in the app. This script only talks to the Overpass API;
it never scrapes third-party toilet directories.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app.config import _load_dotenv  # noqa: E402
from app.seed import CSV_FIELDS  # noqa: E402

_load_dotenv(ROOT / ".env")

from app.coverage import BBOX as DEFAULT_BBOX, in_coverage  # noqa: E402
OVERPASS_URL = os.environ.get("OVERPASS_URL", "https://overpass-api.de/api/interpreter")
MIRRORS = ["https://overpass.private.coffee/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]
USER_AGENT = "thane-toilet-locator/0.1 (open-source civic project)"



def build_query(bbox: str, include_host: bool = False, timeout: int = 90) -> str:
    s, w, n, e = (x.strip() for x in bbox.split(","))
    b = f"({s},{w},{n},{e})"
    host = (f'\n  nwr["toilets"="yes"]["amenity"!="toilets"]{b};' if include_host else "")
    return f"""
[out:json][timeout:{timeout}];
(
  node["amenity"="toilets"]{b};
  way["amenity"="toilets"]{b};
  relation["amenity"="toilets"]{b};{host}
);
out center tags;
""".strip()


def fetch(query: str, url: str = OVERPASS_URL, retries: int = 3) -> dict:
    """Try the main Overpass server, then public mirrors."""
    last = None
    for u in [url] + [m for m in MIRRORS if m != url]:
        try:
            return _fetch_one(query, u, retries)
        except (requests.RequestException, ValueError) as exc:
            print(f"  {u} failed: {exc}", file=sys.stderr)
            last = exc
    raise SystemExit(f"All Overpass servers failed: {last}")


def _fetch_one(query: str, url: str, retries: int) -> dict:
    for attempt in range(1, retries + 1):
        try:
            r = requests.post(url, data={"data": query}, timeout=180, headers={"User-Agent": USER_AGENT})
            if r.status_code in (429, 504):
                raise requests.HTTPError(f"Overpass busy ({r.status_code})")
            r.raise_for_status()
            return r.json()
        except (requests.RequestException, ValueError) as exc:
            if attempt == retries:
                raise
            wait = 15 * attempt
            print(f"  attempt {attempt} failed ({exc}); retrying in {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError("unreachable")


# ---------------------------------------------------------------------------
# Normalisation
# ---------------------------------------------------------------------------
YES = {"yes", "true", "1", "designated"}
NO = {"no", "false", "0"}
AMOUNT_RE = re.compile(r"(\d+(?:\.\d+)?)")


def tri(v: str | None) -> bool | None:
    if v is None:
        return None
    v = v.strip().lower()
    return True if v in YES else False if v in NO else None


def raw_fee(tags: dict) -> str:
    fee = (tags.get("fee") or tags.get("toilets:fee") or "").strip().lower()
    return "yes" if fee in YES else "no" if fee in NO else "unknown"


def parse_fee(tags: dict) -> tuple[str, float | None]:
    """fee=yes/no + charge='INR 5' / '₹5' / '5 INR/person' -> ('paid', 5.0)."""
    fee = (tags.get("fee") or tags.get("toilets:fee") or "").strip().lower()
    charge = tags.get("charge") or tags.get("toilets:charge") or ""
    amount = None
    m = AMOUNT_RE.search(charge.replace(",", ""))
    if m:
        amount = float(m.group(1))
    if fee in NO:
        return "free", None
    if fee in YES or amount:
        return "paid", amount
    if fee:  # e.g. 'donation', 'customers'
        return "unknown", amount
    return "unknown", None


def norm_access(tags: dict, host_feature: bool) -> str:
    a = (tags.get("toilets:access") or tags.get("access") or "").strip().lower()
    if a in ("yes", "public"):
        return "public"
    if a in ("customers", "permissive", "private", "no"):
        return a
    return "customers" if host_feature else "unknown"


def norm_wheelchair(tags: dict) -> str:
    w = (tags.get("toilets:wheelchair") or tags.get("wheelchair") or "").strip().lower()
    return w if w in ("yes", "limited", "no") else "unknown"


def facility_type(tags: dict, host_feature: bool) -> str:
    if not host_feature:
        if tri(tags.get("female")) and tri(tags.get("male")) is False:
            return "women_only"
        return "public"
    for key in ("amenity", "shop", "railway", "public_transport", "tourism", "leisure"):
        if tags.get(key):
            return f"{key}:{tags[key]}"
    return "other"


def normalise(el: dict) -> dict | None:
    tags = el.get("tags", {})
    lat = el.get("lat") or (el.get("center") or {}).get("lat")
    lng = el.get("lon") or (el.get("center") or {}).get("lon")
    if lat is None or lng is None:
        return None
    host = tags.get("amenity") != "toilets"
    fee_status, amount = parse_fee(tags)
    name = tags.get("name") or tags.get("name:en")
    if host and name:
        name = f"{name} (toilets)"
    oh = tags.get("opening_hours") or tags.get("toilets:opening_hours")
    blob = " ".join(str(v) for v in (name, tags.get("operator"), tags.get("description"))).lower()
    female, male = tri(tags.get("female")), tri(tags.get("male"))
    osm_id = f"{el['type']}/{el['id']}"
    return {
        "source_key": f"osm:{osm_id}",
        "source": "osm",
        "osm_id": osm_id,
        "name": name,
        "lat": round(float(lat), 7),
        "lng": round(float(lng), 7),
        "coord_status": "osm",
        "ward": None,
        "locality": tags.get("addr:suburb") or tags.get("addr:neighbourhood"),
        "facility_type": facility_type(tags, host),
        "fee": raw_fee(tags),
        "charge": tags.get("charge") or tags.get("toilets:charge"),
        "fee_status": fee_status,
        "fee_amount_inr": amount,
        "access": norm_access(tags, host),
        "wheelchair": norm_wheelchair(tags),
        "female": female,
        "male": male,
        "unisex": tri(tags.get("unisex")),
        # 'pink'/'she toilet' is not an OSM tag; this name heuristic MUST be confirmed manually.
        "is_pink": bool(re.search(r"\b(pink|she)\b", blob)) or (female is True and male is False),
        "changing_table": tri(tags.get("changing_table") or tags.get("toilets:changing_table")),
        "drinking_water": tri(tags.get("drinking_water")),
        "shower": tri(tags.get("shower")),
        "opening_hours": oh,
        "is_24x7": (oh or "").strip() == "24/7",
        "operator": tags.get("operator"),
        "verified_by": None,
        "verified_on": None,
        "source_ref": f"https://www.openstreetmap.org/{osm_id}",
    }


def write_outputs(rows: list[dict], out_dir: Path, stem: str) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path, gj_path = out_dir / f"{stem}.csv", out_dir / f"{stem}.geojson"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: ("" if r.get(k) is None else r[k]) for k in CSV_FIELDS})
    features = [{
        "type": "Feature",
        "geometry": {"type": "Point", "coordinates": [r["lng"], r["lat"]]},
        "properties": {k: r.get(k) for k in CSV_FIELDS if k not in ("lat", "lng")},
    } for r in rows]
    gj_path.write_text(json.dumps({"type": "FeatureCollection", "features": features}, ensure_ascii=False, indent=1),
                       encoding="utf-8")
    return csv_path, gj_path


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bbox", default=DEFAULT_BBOX, help="south,west,north,east")
    ap.add_argument("--out-dir", default=str(ROOT / "data" / "seed"))
    ap.add_argument("--from-file", help="normalise a saved Overpass JSON instead of fetching")
    ap.add_argument("--save-raw", action="store_true", help="also save the raw Overpass response")
    ap.add_argument("--include-private", action="store_true", help="keep access=private/no facilities")
    ap.add_argument("--include-host-toilets", action="store_true",
                    help="also fetch toilets=yes on fuel stations, malls, stations etc.")
    args = ap.parse_args()

    if args.from_file:
        raw = json.loads(Path(args.from_file).read_text(encoding="utf-8"))
    else:
        q = build_query(args.bbox, args.include_host_toilets)
        print(f"Querying Overpass for bbox {args.bbox} ...")
        raw = fetch(q)
        if args.save_raw:
            Path(args.out_dir).mkdir(parents=True, exist_ok=True)
            (Path(args.out_dir) / "osm_raw.json").write_text(json.dumps(raw), encoding="utf-8")

    rows, skipped = [], 0
    for el in raw.get("elements", []):
        r = normalise(el)
        if r is None or (not args.include_private and r["access"] in ("private", "no")) \
                or not in_coverage(r["lat"], r["lng"], args.bbox):
            skipped += 1
            continue
        rows.append(r)
    csv_path, gj_path = write_outputs(rows, Path(args.out_dir), "osm_toilets")
    paid = sum(r["fee_status"] == "paid" for r in rows)
    free = sum(r["fee_status"] == "free" for r in rows)
    print(f"Wrote {len(rows)} toilets ({free} free, {paid} paid, {len(rows) - free - paid} unknown fee; "
          f"{skipped} skipped)\n  {csv_path}\n  {gj_path}")


if __name__ == "__main__":
    main()
