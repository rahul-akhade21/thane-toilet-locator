#!/usr/bin/env python3
"""Import BMC's "Map of Public Toilets in Mumbai" (published on OpenCity) for merging
with merge_csv.py.

    python scripts/import_opencity.py                      # uses data/opencity/raw/*.kml|kmz|geojson if present
    python scripts/import_opencity.py --file toilets.kml   # use a specific file

OpenCity sits behind Cloudflare's bot check, so scripts (including GitHub Actions)
usually can't download the file. Download it once in your browser from the dataset
page and commit it to data/opencity/raw/. The workflow re-imports it on every push.

Source:  https://data.opencity.in/dataset/mumbai-public-toilets-map
         Brihanmumbai Municipal Corporation (portal.mcgm.gov.in, SWM department), via OpenCity.
Licence: listed on OpenCity as "Other (Public Domain) [Open Data]". Keep the
         attribution "BMC via OpenCity" in the app.

The file (Dec 2025 version) has ~8,400 toilet blocks with Address, Ward,
Count_of_F / Count_of_M (seats for women / men) and a GlobalID. Blocks that share
exactly the same coordinates are combined into one row (seat counts added up).
There is no fee or opening-hours data: those come from crowd reports.
Output: data/opencity/bmc_toilets.csv (same columns as the Smart City CSV).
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
from app.coverage import BBOX as DEFAULT_BBOX, in_coverage  # noqa: E402
from fetch_osm import USER_AGENT  # noqa: E402

CKAN = "https://data.opencity.in/api/3/action/package_show?id=mumbai-public-toilets-map"
DATASET_URL = "https://data.opencity.in/dataset/mumbai-public-toilets-map"
OUT_FIELDS = ["manual_id", "name", "lat", "lng", "coord_status", "ward", "locality", "facility_type", "is_pink",
              "female", "male", "unisex", "fee_status", "fee_amount_inr", "wheelchair", "changing_table",
              "drinking_water", "shower", "opening_hours", "operator", "source_ref", "verified_by", "verified_on",
              "no_merge", "notes", "details"]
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


# BMC ward code -> area name (for the locality line in the app)
WARDS = {
    "A": "Colaba / Fort", "B": "Sandhurst Road / Dongri", "C": "Marine Lines / Kalbadevi", "D": "Grant Road / Malabar Hill",
    "E": "Byculla", "FN": "Matunga / Sion", "FS": "Parel", "GN": "Dadar / Mahim / Dharavi", "GS": "Worli / Prabhadevi",
    "HE": "Bandra (E) / Santacruz (E)", "HW": "Bandra (W) / Khar (W)", "KE": "Andheri (E)", "KW": "Andheri (W)",
    "L": "Kurla", "ME": "Chembur (E) / Mankhurd", "MW": "Chembur", "N": "Ghatkopar", "PN": "Malad",
    "PS": "Goregaon", "RC": "Borivali", "RN": "Dahisar", "RS": "Kandivali", "S": "Bhandup / Powai / Vikhroli",
    "T": "Mulund",
}


def _int(v) -> int | None:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def to_rows(recs: list[dict]) -> list[dict]:
    """Combine blocks at identical coordinates, then shape like the Smart City CSV."""
    groups: dict[tuple, list[dict]] = {}
    for r in recs:
        groups.setdefault((round(r["lat"], 6), round(r["lng"], 6)), []).append(r)
    rows = []
    for (lat, lng), grp in groups.items():
        ex = [g.get("extra") or {} for g in grp]
        f = [_int(e.get("Count_of_F")) for e in ex]
        m = [_int(e.get("Count_of_M")) for e in ex]
        fs = sum(x for x in f if x) if any(x is not None for x in f) else None
        ms = sum(x for x in m if x) if any(x is not None for x in m) else None
        addr = next((e.get("Address") for e in ex if e.get("Address")), None) or grp[0].get("name") or "BMC public toilet"
        ward = next((e.get("Ward") for e in ex if e.get("Ward")), "")
        gid = sorted(e.get("GlobalID") or "" for e in ex)[0]
        key = gid or hashlib.sha1(f"{lat:.6f},{lng:.6f}".encode()).hexdigest()[:12]
        seats = " + ".join(x for x in (f"{fs} women's" if fs else "", f"{ms} men's" if ms else "") if x)
        note = f"{len(grp)} blocks at this point. " if len(grp) > 1 else ""
        rows.append({
            "manual_id": f"BMC-{key}",
            "name": " ".join(addr.split())[:120],
            "lat": lat, "lng": lng, "coord_status": "official",
            "ward": ward, "locality": WARDS.get(ward.upper(), "Mumbai") + " (Mumbai)",
            "facility_type": "community", "is_pink": "",
            "female": "" if fs is None else int(fs > 0),
            "male": "" if ms is None else int(ms > 0),
            "unisex": "", "fee_status": "", "fee_amount_inr": "", "wheelchair": "", "changing_table": "",
            "drinking_water": "", "shower": "", "opening_hours": "",
            "operator": "BMC",
            "source_ref": f"BMC via OpenCity ({DATASET_URL}), public domain",
            "verified_by": "", "verified_on": "", "no_merge": "",
            "notes": "",
            "details": f"{note}{'Seats: ' + seats if seats else ''}".strip(),
        })
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--file", help="local KML/KMZ/GeoJSON instead of downloading")
    ap.add_argument("--bbox", default=DEFAULT_BBOX)
    ap.add_argument("--out", default=str(ROOT / "data" / "opencity" / "bmc_toilets.csv"))
    args = ap.parse_args()

    raw = sorted(p for p in (ROOT / "data" / "opencity" / "raw").glob("*")
                 if p.suffix.lower() in (".kml", ".kmz", ".geojson", ".json"))
    src = args.file or (str(raw[-1]) if raw else None) or find_resource_url()
    data, where = load_bytes(src)
    recs = parse_geojson(data) if data.lstrip()[:1] == b"{" else parse_kml(data)
    inside = [r for r in recs if in_coverage(r["lat"], r["lng"], args.bbox)]
    rows = to_rows(inside)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=OUT_FIELDS)
        wr.writeheader()
        wr.writerows(rows)
    print(f"OpenCity/BMC: {len(recs)} toilet blocks in {where}; {len(inside)} inside the service area; "
          f"{len(rows)} distinct locations written to {args.out}")


if __name__ == "__main__":
    main()
