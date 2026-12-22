# Mumbai & Thane Public Toilet Locator

[![CI](https://github.com/rahul-akhade21/thane-toilet-locator/actions/workflows/ci.yml/badge.svg)](https://github.com/rahul-akhade21/thane-toilet-locator/actions/workflows/ci.yml)

**Live demo:** https://thane-toilet-locator.mumbaitoilet.workers.dev/ (the API runs on a free server, so the first visit can take up to a minute to load)

<!-- To replace the recording, save a new one (about 15 seconds) as docs/demo.gif. -->
<img src="docs/demo.gif" width="300" alt="Finding toilets near Dadar, widening the search to 10 km, filtering for wheelchair access and rating a toilet">

The map holds <!-- count:start -->**6,900 toilet locations**<!-- count:end -->, merged from OpenStreetMap, BMC's public toilet map and Thane Smart City listings (the pipeline also takes manually verified entries; there are none yet). Eight of the listings are Thane Smart City restrooms, whose pins are approximate until someone surveys them.

A mobile-first PWA that finds the nearest public toilet in Mumbai and Thane (West, East, Kalwa, Mumbra), with distance, cleanliness rating, free/paid status, gender/amenity icons and one-tap directions. It's built on a hybrid data pipeline: OpenStreetMap, BMC's public toilet map (via OpenCity), Thane Smart City urban restrooms and manually verified records, plus crowd ratings and fee reports.

## Architecture

```mermaid
flowchart TD
    OSM["OpenStreetMap<br/>Overpass API"] -->|fetch_osm.py| M
    BMC["BMC toilet map<br/>OpenCity KML"] -->|import_opencity.py| M
    TSC["Thane Smart City CSV"] --> M
    MAN["Manual CSV<br/>site visits"] --> M
    M["merge_csv.py<br/>Haversine + grid-hash dedupe, 30 m"] --> SEED["toilets_merged.csv<br/>+ dedupe_report.csv"]
    SEED --> L["load_db.py<br/>upsert by source_key"]
    L --> PG[("PostgreSQL + PostGIS<br/>GiST index")]
    L --> SL[("SQLite<br/>R*Tree index")]
    PG --> API["FastAPI<br/>search, filters, ratings, spam guards"]
    SL --> API
    API <-->|JSON| PWA["Mobile-first PWA<br/>Leaflet, service worker"]
```

The API uses one database at a time, chosen by `DATABASE_URL`: PostGIS in production, SQLite for development and tests. Both run the same queries, and CI checks that they give the same answers.

## Performance & Benchmarks

Response time of `GET /api/toilets/nearby` on SQLite with the R*Tree index:

<!-- benchmark:start -->
| Query | Toilets in radius (average) | Min | Median | p95 |
|---|---:|---:|---:|---:|
| 2 km, no filters | 169 | 1.0 ms | 5.0 ms | 8.9 ms |
| 2 km, women | 169 | 0.8 ms | 4.9 ms | 8.6 ms |
| 5 km, women + public access | 764 | 1.0 ms | 9.7 ms | 13.4 ms |
| 5 km, rated 3+ | 764 | 1.0 ms | 9.9 ms | 23.7 ms |
| 10 km, wheelchair | 2,228 | 1.2 ms | 5.1 ms | 10.4 ms |
| 10 km, no filters, 300 results | 2,228 | 10.4 ms | 26.1 ms | 34.2 ms |

Measured on 2026-12-22: 100 requests per row over local HTTP, one at a time, cycling through 55 areas of Mumbai and Thane; 6,900 toilets and 5,000 synthetic ratings in SQLite 3.55.0; Python 3.13.18 on a 4-core Linux machine.
<!-- benchmark:end -->

These are local numbers without internet or proxy delay, so the live site is slower. To measure again and update this section: `python scripts/robustness_check.py --update-readme`.

## Project layout

```
thane-toilet-locator/
├── app/                      FastAPI backend
│   ├── main.py               API routes + serves the PWA
│   ├── db.py                 SQLite (R*Tree) and PostGIS backends, same interface
│   ├── rating.py             damped, recency-weighted cleanliness + fee consensus
│   ├── hours.py              opening_hours evaluator ("Open now", IST)
│   ├── ratelimit.py          salted reporter hash + sliding-window limiter
│   ├── localities.py         fallback locality picker (approximate centres)
│   ├── geo.py, config.py
├── db/
│   ├── schema_postgis.sql    tables, GiST index, nearby_toilets(), rating/fee functions
│   └── schema_sqlite.sql     same tables + R*Tree spatial index
├── scripts/
│   ├── fetch_osm.py          Overpass → data/seed/osm_toilets.{csv,geojson}
│   ├── merge_csv.py          OSM + Smart City + manual → toilets_merged.{csv,geojson} + dedupe_report.csv
│   ├── import_opencity.py    BMC toilet map (KML) → data/opencity/bmc_toilets.csv
│   ├── load_db.py            upsert a seed CSV into the database
│   ├── robustness_check.py   tests + benchmark + secret scan + hostile-input check
│   └── make_demo_seed.py     fake, clearly labelled demo data for trying the UI
├── data/
│   ├── smart_city/thane_smart_city_restrooms.csv   8 urban restrooms (placeholder pins) + empty slots
│   ├── manual/TEMPLATE_verified_facilities.csv     template for your own verified additions
│   └── seed/                 generated files
├── web/                      PWA: index.html, app.js, styles.css, sw.js, manifest, icons, vendored Leaflet 1.9.4
├── tests/                    pytest: pipeline, spatial, rating, hours, abuse guards, API, PostGIS parity
└── .github/workflows/        ci.yml (tests on every push), refresh-osm-data.yml (monthly data refresh)
```

## Quick start (SQLite, about 2 minutes)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                       # edit IP_HASH_SALT at least

# Real data (needs internet access to overpass-api.de):
python scripts/fetch_osm.py                # → data/seed/osm_toilets.csv/.geojson
python scripts/merge_csv.py --osm data/seed/osm_toilets.csv     # + data/smart_city/*.csv automatically
python scripts/load_db.py data/seed/toilets_merged.csv

# Optional: fake demo toilets + reviews so the UI has something to show (banner says DEMO)
python scripts/make_demo_seed.py && python scripts/load_db.py data/seed/demo_toilets.csv --demo-reviews

uvicorn app.main:app --host 0.0.0.0 --port 8000
# open http://localhost:8000  (localhost counts as secure, so GPS works on the same machine)
pytest -v
python scripts/robustness_check.py         # tests, benchmark, secret scan, hostile-input check
```

To remove demo rows later, delete `data/thane_toilets.db` and reload, or run `DELETE FROM toilets WHERE source='demo'`.

### PostgreSQL + PostGIS

```bash
createdb thane_toilets
export DATABASE_URL=postgresql://user:pass@localhost:5432/thane_toilets
python scripts/load_db.py data/seed/toilets_merged.csv     # applies db/schema_postgis.sql automatically
psql "$DATABASE_URL" -c "SELECT name, distance_m, cleanliness, fee_status FROM nearby_toilets(19.1862, 72.9759, 1500, 10);"
```

The API picks its backend from `DATABASE_URL`. CI tests both backends (PostgreSQL 16 + PostGIS 3, and SQLite). To run the PostGIS tests yourself, set `TEST_POSTGRES_URL` to an empty, disposable database. The radius query on Postgres uses the GiST index (`Index Scan using toilets_geog_gix`). Schema files are idempotent, but they don't migrate existing tables, so add an `ALTER TABLE` when you add columns later.

## Data pipeline

1. **OpenStreetMap (automated).** `fetch_osm.py` queries `amenity=toilets` nodes, ways and relations with `out center` for the service area in `app/coverage.py`. That's Mumbai + Thane (box `18.89,72.77,19.30,73.07`) with Navi Mumbai, Mira-Bhayander and Uran/JNPT cut out; the edges are approximate. It normalises `fee` (yes/no/unknown) + `charge` (to fee_status and an INR amount), `access`, `wheelchair`, `female/male/unisex`, `changing_table`, `drinking_water`, `shower`, `opening_hours`, `name`, `operator`, `osm_id`, `lat`, `lng`. `access=private/no` is dropped unless you pass `--include-private`. `--include-host-toilets` also pulls `toilets=yes` on fuel stations, malls and similar. `--from-file raw.json` re-normalises a saved response.
2. **Thane Smart City urban restrooms (guaranteed).** `data/smart_city/thane_smart_city_restrooms.csv` lists Gaodevi Maidan/Thane Station, Platform 2, Talavpali, Vandana Cinema Bus Depot, Court Naka, Kalwa Bridge, Anandnagar Jakatnaka and Parsik-Retibander. **Their coordinates are placeholders** estimated from public knowledge of those landmarks, so they can be hundreds of metres off. They're marked `coord_status=placeholder`, and the app shows them with an "Approx. location" badge and a dashed map marker. Empty `TMC-PINK-xx` / `TMC-CT-xx` slots are ready for the remaining pink and community toilets.
3. **BMC toilets via OpenCity (all of Mumbai).** `import_opencity.py` reads BMC's "Map of Public Toilets in Mumbai" from [OpenCity](https://data.opencity.in/dataset/mumbai-public-toilets-map) (licence listed as public domain; source portal.mcgm.gov.in, SWM department). The December 2025 file has 8,411 toilet blocks in all 24 wards. Blocks at identical coordinates become one location, which gives 6,671 locations, each with ward, area name and women's/men's seat counts. It has no fee or opening-hours data, so those come from crowd reports. Pins are BMC's own (`coord_status=official`) and look rounded to about 30 m. Entries from one official list are never merged with each other, not even through an OSM point between them. OpenCity blocks automated downloads (Cloudflare bot check), so the KML is committed in `data/opencity/raw/`; drop a newer download there to update. The footer credits "BMC via OpenCity".
4. **Merge + dedupe.** `merge_csv.py` treats points less than 30 m apart (Haversine, via a grid spatial hash) as one facility. Curated values override OSM field by field. A curated pin replaces the OSM pin only when `coord_status=surveyed`. A pink/she toilet is never merged into a general block next to it, whatever the source. `dedupe_report.csv` lists every merge, every near-miss (30–60 m) and, for each placeholder, every OSM toilet within 300 m as a "candidate, verify and fix coordinates" row. Swapped lat/lng are auto-fixed, and points outside the box are rejected and reported.
5. **Load.** `load_db.py` upserts by `source_key`, so it's safe to re-run. `--deactivate-missing` hides rows that are gone from the source but keeps their reviews.

**Field-verification workflow:** stand at the entrance, copy the phone's GPS into `lat,lng`, set `coord_status=surveyed`, fill in `verified_by` and `verified_on`, re-run merge and load.

### What needs manual verification (not automated)

| Source | Why it can't be automated | What to do |
|---|---|---|
| **SBM-Urban** (sbmurban.org, Swachhata app, ODF/ODF++ certification docs) | Lists are PDFs or app-only, often counts per ward rather than pins; no open API with coordinates, fee or status | Use as a checklist of facilities to visit; enter verified rows in the manual CSV |
| **data.gov.in** | Toilet datasets are mostly aggregate per-ULB counts or stale snapshots, rarely geocoded per facility | Use only to cross-check totals per ward |
| **Thane Smart City / TMC** (press releases, tenders, RTI replies) | Names and landmarks, no reliable pins; fee and operator change with contracts | Placeholder rows → site visit → `surveyed` |
| **Google Maps "SBM Toilet" listings** | Google's terms forbid scraping or bulk copying | Don't import; verify on the ground instead |
| **Third-party directories** (e.g. toiletsdirectory.com) | Their compilation is their copyright/terms; accuracy is unknown | **Not scraped by this project.** Use only as a hint of where to look, then record what *you* verify on site |

## API

| Method | Route | Notes |
|---|---|---|
| GET | `/api/toilets/nearby?lat=&lng=&radius_meters=2000&limit=30` | Sorted by distance. `total_in_radius` counts everything in the radius, before filters and `limit`. Each row has `distance_m`, `distance_km`, `distance_label`, `cleanliness{score,review_count}`, `fee{status,amount_inr}`, `open_now`, gender/amenity flags, `coord_status`. Optional filters: `open_now`, `access=public\|customers`, `fee=free\|paid`, `min_rating`, `gender=women\|men\|unisex`, `wheelchair`, `changing_table`, `drinking_water`, `shower` |
| GET | `/api/toilets/{id}` | Detail + 5 latest reviews |
| POST | `/api/toilets/{id}/reports` | `{rating?, comment?, fee_status?, fee_amount_inr?, reporter_lat?, reporter_lng?, form_elapsed_ms, website}`: rating and/or fee update in one call |
| GET | `/api/config`, `/api/localities`, `/api/health` | Client bootstrap |

Interactive docs: `/docs`.

## Rating engine

* **Cleanliness:** each review's weight is `0.5^(age_days/90)`, halved if the reporter wasn't within 300 m of the toilet. Score = `(C·m + Σw·r) / (C + Σw)` with prior `m=3.0` and `C=2` pseudo-reviews. So one 5★ review shows **3.7**, not 5.0, and a year-old review counts about 6% as much as today's. Tunable in `.env`. The same maths lives in `toilet_cleanliness()` (SQL) and `app/rating.py`.
* **Free/paid consensus:** the catalogue value counts as one vote (two if manually verified), and each crowd report is a recency-weighted vote (half-life 60 days). Free share ≥ 0.65 gives **Free**, ≤ 0.35 gives **Paid**, and anything in between is shown as "reports differ". The fee amount is the latest paid report, falling back to the OSM `charge` tag.

## Spam / abuse safeguards

* A honeypot field: bots get a fake 200, and nothing is stored.
* Forms submitted in under `MIN_FORM_SECONDS` are rejected.
* One rating and one fee report per toilet per reporter per 24 h (checked in the DB, so a double tap can't store two, and also remembered in localStorage on the client).
* A sliding-window limit of 5 submissions per 10 min per reporter. It's in-process, so swap in Redis if you run several workers.
* The reporter is identified by a salted SHA-256 of IP + User-Agent, and raw IPs are never stored. Set `TRUST_PROXY_HEADERS=true` behind a proxy.
* Comments are capped at 280 chars, and links are rejected.
* Reports from more than 300 m away still count, at half weight.
* `is_hidden` columns on reviews and reports allow moderation without deleting.

## Hosting

See [DEPLOY.md](DEPLOY.md): the app (`web/`) on Cloudflare Pages, with `functions/api/[[path]].js` forwarding `/api/*` to the FastAPI service on Render (`render.yaml`), and Postgres + PostGIS on Neon. `netlify.toml` does the same job if you host the app on Netlify instead.

## HTTPS is required for GPS

Mobile browsers (Chrome, Safari, Firefox) **only expose `navigator.geolocation` on secure origins**: `https://…` or `http://localhost`. If you open `http://192.168.x.x:8000` on a phone, the browser refuses location without even prompting. The app detects this (`window.isSecureContext`) and goes straight to the locality / pin-drop fallback.

* **Testing on a phone:** use a tunnel (`cloudflared tunnel --url http://localhost:8000` or `ngrok http 8000`). Or create a local certificate with `mkcert` and run `uvicorn app.main:app --host 0.0.0.0 --ssl-keyfile key.pem --ssl-certfile cert.pem`, then install the mkcert root CA on the phone.
* **Production:** put Caddy or nginx with Let's Encrypt in front (Caddy does it automatically: `toilets.example.in { reverse_proxy localhost:8000 }`). Set `TRUST_PROXY_HEADERS=true`.
* Service workers (offline/PWA install) also require HTTPS. The server sends `Permissions-Policy: geolocation=(self)`.

## Map tiles

The default is `tile.openstreetmap.org` raster tiles. That's fine for an MVP, but OSM's [tile usage policy](https://operations.osmfoundation.org/policies/tiles/) forbids heavy app traffic. Before launch, either set `TILE_URL` to a raster provider you have a plan with, or switch to **OpenFreeMap**. OpenFreeMap serves free *vector* tiles, so it needs MapLibre GL, e.g. the `@maplibre/maplibre-gl-leaflet` plugin with style `https://tiles.openfreemap.org/styles/liberty`. Keep the "© OpenStreetMap contributors" attribution either way.

## Data disclaimer (shown in the app footer)

> Toilet data © OpenStreetMap contributors (ODbL), Thane Smart City / TMC listings and community reports. Ratings, fees and hours are crowd-sourced and can be out of date; pins marked "approx." are not yet verified. Please check on arrival.

If you redistribute the merged dataset, ODbL share-alike applies to the OSM-derived parts. Consider contributing verified toilets back to OpenStreetMap.

## Known limitations / next steps

* Smart City pins and locality centres are approximate until surveyed.
* No admin/moderation UI yet: use SQL on `is_hidden`.
* The opening-hours parser covers common forms (`24/7`, `Mo-Sa 06:00-22:00; Su off`, ranges past midnight). Anything else shows as "hours unknown" and doesn't pass "Open now".
* The rate limiter and the double-tap guard are per-process (use Redis for multiple workers).
* The spam limits identify a reporter by IP + browser name, so they stop casual abuse, not a determined script: changing the browser name counts as a new reporter, and anyone calling the Render address directly can fake `X-Forwarded-For`. The fix is a secret header shared by the Cloudflare Worker and the API.
