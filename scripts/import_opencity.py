#!/usr/bin/env python3
"""Import BMC's "Map of Public Toilets in Mumbai" (published on OpenCity) and keep
only the points inside THANE_BBOX, for merging with merge_csv.py.

    python scripts/import_opencity.py                      # uses data/opencity/raw/*.kml|kmz|geojson if present
    python scripts/import_opencity.py --file toilets.kml   # use a specific file

OpenCity sits behind Cloudflare's bot check, so scripts (including GitHub Actions)
usually can't download the file. Download it once in your browser from the dataset
page and commit it to data/opencity/raw/. The workflow re-imports it on every push.

Source:  https://data.opencity.in/dataset/mumbai-public-toilets-map
         Brihanmumbai Municipal Corporation (portal.mcgm.gov.in), via OpenCity.
Licence: listed on OpenCity as "Other (Public Domain) [Open Data]". Keep the
         attribution "Toilet locations: BMC via OpenCity" in the app.

Why only a few rows: BMC covers Mumbai, which ends at the Thane border. Inside the
Thane box that means Mulund (and the Anand Nagar / Mulund check-naka edge), which is
handy for people right at the border. Those rows are labelled "Mumbai (BMC)".
Output: data/opencity/bmc_toilets_in_bbox.csv (same columns as the Smart City CSV).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import io
import json
import re
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from fetch_osm import DEFAULT_BBOX, USER_AGENT  # noqa: E402

CKAN = "https://data.opencity.in/api/3/action/package_show?id=mumbai-public-toilets-map"
DATASET_URL = "https://data.opencity.in/dataset/mumbai-public-toilets-map"
OUT_FIELDS = ["manual_id", "name", "lat", "lng", "coord_status", "ward", "locality", "facility_type", "is_pink",
              "female", "male", "unisex", "fee_status", "fee_amount_inr", "wheelchair", "changing_table",
              "drinking_water", "shower", "opening_hours", "operator", "source_ref", "verified_by", "verified_on",
              "no_merge", "notes"]
TAG = re.compile(r"<[^>]+>")


def find_resource_url() -> str:
    """Ask OpenCity's CKAN API for the file; fall back to reading the dataset page."""
    h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    r = requests.get(CKAN, timeout=60, headers=h)
    try:
        res = r.json()["result"]["resources"]
        for fmt in ("KML", "KMZ", "GEOJSON", "CSV"):
            for x in res:
                if (x.get("format") or "").upper() == fmt or x.get("url", "").lower().endswith("." + fmt.lower()):
                    return x["url"]
    except (ValueError, KeyError):
        print(f"  CKAN API gave HTTP {r.status_code} {r.headers.get('content-type')}: {r.text[:150]!r}")
    page = requests.get(DATASET_URL, timeout=60, headers={"User-Agent": USER_AGENT})
    links = re.findall(r'href="([^"]+)"', page.text)
    for pat in (r"\.km[lz](\?|$)", r"/download/", r"/resource/[0-9a-f-]{36}$"):
        for href in links:
            if re.search(pat, href, re.I):
                url = requests.compat.urljoin(DATASET_URL, html.unescape(href))
                if pat.endswith("$") and "/download" not in url:   # resource page: look one level deeper
                    sub = requests.get(url, timeout=60, headers={"User-Agent": USER_AGENT}).text
                    dl = re.findall(r'href="([^"]+(?:\.km[lz]|/download/[^"]+))"', sub, re.I)
                    if dl:
                        return requests.compat.urljoin(url, html.unescape(dl[0]))
                    continue
                return url
    raise SystemExit(f"Could not find the KML on {DATASET_URL} (HTTP {page.status_code}); "
                     f"download it by hand and run with --file")


def load_bytes(src: str) -> tuple[bytes, str]:
    if Path(src).exists():
        return Path(src).read_bytes(), src
    r = requests.get(src, timeout=180, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    return r.content, src


def text_of(desc: str) -> str:
    return " ".join(html.unescape(TAG.sub(" ", desc or "")).split())


def parse_kml(data: bytes) -> list[dict]:
    if data[:2] == b"PK":  # KMZ
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            data = z.read(next(n for n in z.namelist() if n.lower().endswith(".kml")))
    root = ET.fromstring(data)
    out = []
    for pm in root.iter():
        if not pm.tag.endswith("Placemark"):
            continue
        rec: dict = {}
        for el in pm.iter():
            t = el.tag.split("}")[-1]
            if t == "name" and "name" not in rec:
                rec["name"] = (el.text or "").strip()
            elif t == "description":
                rec["description"] = text_of(el.text or "")
            elif t == "coordinates" and "lat" not in rec:
                first = (el.text or "").split()[0]
                lng, lat = (float(x) for x in first.split(",")[:2])
                rec["lat"], rec["lng"] = lat, lng
            elif t in ("Data", "SimpleData"):
                key = el.get("name") or ""
                val = el.findtext("{*}value") if t == "Data" else el.text
                rec.setdefault("extra", {})[key] = (val or "").strip()
        if "lat" in rec:
            out.append(rec)
    return out


def parse_geojson(data: bytes) -> list[dict]:
    out = []
    for f in json.loads(data)["features"]:
        g = f.get("geometry") or {}
        if g.get("type") != "Point":
            continue
        p = f.get("properties") or {}
        out.append({"name": p.get("name") or p.get("Name") or "", "description": text_of(str(p.get("description", ""))),
                    "lng": g["coordinates"][0], "lat": g["coordinates"][1], "extra": p})
    return out


def count_in(blob: str, *words: str) -> int | None:
    for w in words:
        m = re.search(rf"\b{w}\b\D{{0,25}}(\d+)", blob, re.I)
        if m:
            return int(m.group(1))
    return None


def to_row(rec: dict) -> dict:
    extra = rec.get("extra") or {}
    blob = " ".join([rec.get("description", "")] + [f"{k} {v}" for k, v in extra.items()])
    ladies = count_in(blob, "ladies", "female", "women")
    gents = count_in(blob, "gents", "male", "men")
    lower = blob.lower()
    key = hashlib.sha1(f"{rec['lat']:.5f},{rec['lng']:.5f}".encode()).hexdigest()[:10]
    return {
        "manual_id": f"BMC-{key}",
        "name": (rec.get("name") or "BMC public toilet").strip()[:120],
        "lat": round(rec["lat"], 7), "lng": round(rec["lng"], 7),
        "coord_status": "official",
        "ward": extra.get("Ward") or extra.get("ward") or "",
        "locality": "Mumbai (BMC)",
        "facility_type": "pay_and_use" if "pay" in lower else "community" if "community" in lower else "public",
        "is_pink": "",
        "female": "" if ladies is None else int(ladies > 0),
        "male": "" if gents is None else int(gents > 0),
        "unisex": "", "fee_status": "paid" if "pay and use" in lower or "pay & use" in lower else "",
        "fee_amount_inr": "", "wheelchair": "", "changing_table": "", "drinking_water": "", "shower": "",
        "opening_hours": "24/7" if "24 hr" in lower or "24x7" in lower or "24 x 7" in lower else "",
        "operator": "BMC",
        "source_ref": f"BMC via OpenCity ({DATASET_URL}), public domain",
        "verified_by": "", "verified_on": "", "no_merge": "",
        "notes": rec.get("description", "")[:300],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", help="local KML/KMZ/GeoJSON instead of downloading")
    ap.add_argument("--bbox", default=DEFAULT_BBOX)
    ap.add_argument("--out", default=str(ROOT / "data" / "opencity" / "bmc_toilets_in_bbox.csv"))
    args = ap.parse_args()

    raw = sorted(p for p in (ROOT / "data" / "opencity" / "raw").glob("*")
                 if p.suffix.lower() in (".kml", ".kmz", ".geojson", ".json"))
    src = args.file or (str(raw[-1]) if raw else None) or find_resource_url()
    data, where = load_bytes(src)
    recs = parse_geojson(data) if data.lstrip()[:1] == b"{" else parse_kml(data)
    s, w, n, e = (float(x) for x in args.bbox.split(","))
    inside = [r for r in recs if s <= r["lat"] <= n and w <= r["lng"] <= e]
    rows = {}
    for r in inside:
        row = to_row(r)
        rows[row["manual_id"]] = row  # same coordinates twice -> one row
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=OUT_FIELDS)
        wr.writeheader()
        wr.writerows(rows.values())
    print(f"OpenCity/BMC: {len(recs)} toilets in file ({where}); {len(inside)} inside the Thane box {args.bbox}; "
          f"wrote {len(rows)} rows to {args.out}")
    for r in list(rows.values())[:15]:
        print(f"  {r['lat']:.5f},{r['lng']:.5f}  {r['name']}")


if __name__ == "__main__":
    main()
