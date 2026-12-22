"""Mumbai & Thane Public Toilet Locator API + static PWA.

Run:  uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import logging
import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import FastAPI, HTTPException, Path as PathParam, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from .config import ROOT, settings
from .db import CANDIDATE_CAP, NO_CAP, cooldown_since, make_repo
from .geo import format_distance, haversine_m
from .hours import is_open
from .localities import LOCALITIES
from .ratelimit import limiter, reporter_hash

log = logging.getLogger("uvicorn.error")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if settings.trust_proxy_headers and settings.ip_hash_salt in PLACEHOLDER_SALTS:
        log.warning("IP_HASH_SALT is still the public default: set a long random value, "
                    "or stored reporter hashes can be reversed")
    try:
        seed_on_startup()
    except Exception:
        if repo.summary()["toilets"] == 0:
            raise
        # Better to serve the data we have than not to start. The next start tries again.
        log.exception("Could not load the new data; serving what is already in the database")
    yield


PLACEHOLDER_SALTS = {"dev-salt-change-me", "change-me-to-a-long-random-string", ""}
app = FastAPI(title="Mumbai & Thane Public Toilet Locator", version="0.3.0", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["GET", "POST"],
                   allow_headers=["Content-Type"])
repo = make_repo()


def seed_on_startup():
    """SEED_CSV=data/seed/toilets_merged.csv upserts the committed seed on every boot
    (idempotent by source_key), so a git push of fresh data is all a deploy needs."""
    path = settings.seed_csv
    if not path:
        return
    from .seed import read_csv, upsert
    full = ROOT / path  # an absolute path stays as it is
    if full.exists():
        import hashlib
        digest = hashlib.sha256(full.read_bytes()).hexdigest()
        if repo.meta_get("seed_sha256") == digest:
            log.info("Seed %s unchanged; skipping", path)
            return
        log.info("Loading %s", path)
        rows = read_csv(full)
        if rows:
            # Rows that vanished from the seed are hidden (their reviews are kept).
            upsert(repo, rows, deactivate_missing=True)
            repo.meta_set("seed_sha256", digest)
            log.info("Seeded %d toilets from %s", len(rows), path)


URL_RE = re.compile(r"(https?://|www\.|\.(com|in|net|org|co|io|info|biz|xyz)\b"
                    r"|\b[a-z0-9-]+\.[a-z]{2,}/\S)", re.I)   # last part: bit.ly/x, t.me/x
# Control characters: PostgreSQL refuses to store NUL. Tabs and newlines become spaces below.
UNSTORABLE_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, exc: RequestValidationError):
    """FastAPI's usual 422 body without the echoed input. Echoing it crashes with a 500 when
    the input can't be written back as JSON (NaN, Infinity, broken Unicode)."""
    return JSONResponse({"detail": [{k: e[k] for k in ("type", "loc", "msg")} for e in exc.errors()]},
                        status_code=422)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    # Geolocation only for our own origin; never let embedded frames ask for it.
    resp.headers["Permissions-Policy"] = "geolocation=(self)"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


# ---------------------------------------------------------------------------
# Read endpoints
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health():
    return {"ok": True, **repo.summary()}


@app.get("/api/config")
def client_config():
    s = repo.summary()
    return {"tile_url": settings.tile_url, "tile_attribution": settings.tile_attribution, "localities": LOCALITIES,
            "demo_data": s["demo_rows"] > 0, "toilet_count": s["toilets"],
            "min_form_seconds": settings.min_form_seconds}


@app.get("/api/whoami")
def whoami(request: Request):
    """Shows the IP the spam limits see for you (should be your own, not Cloudflare's)."""
    from .ratelimit import client_ip
    return {"ip": client_ip(request), "via_proxy_header": bool(request.headers.get("x-forwarded-for"))}


@app.get("/api/localities")
def localities():
    return LOCALITIES


@app.get("/api/toilets/nearby")
def nearby(
    lat: float = Query(..., ge=-90, le=90),
    lng: float = Query(..., ge=-180, le=180),
    radius_meters: float = Query(2000, gt=0, le=20000),
    limit: int = Query(30, ge=1, le=300),
    open_now: bool = False,
    access: Optional[Literal["public", "customers"]] = None,
    fee: Optional[Literal["free", "paid"]] = None,
    min_rating: Optional[float] = Query(None, ge=1, le=5),
    gender: Optional[Literal["women", "men", "unisex"]] = None,
    city: Optional[Literal["Mumbai", "Thane"]] = None,
    wheelchair: bool = False,
    changing_table: bool = False,
    drinking_water: bool = False,
    shower: bool = False,
):
    """Nearest toilets within radius_meters, sorted by distance (ascending).

    Every filter is optional; unknown values never pass a filter (a toilet with
    unknown opening hours is not "open now"). `total_in_radius` counts every toilet
    in the radius, before filters and `limit`."""
    flags = {"wheelchair": wheelchair, "changing_table": changing_table, "drinking_water": drinking_water,
             "shower": shower, "has_hours": open_now, "has_fee_info": fee, "has_reviews": min_rating,
             f"access_{access}": access, f"gender_{gender}": gender, f"city_{city}": city}
    filters = [name for name, on in flags.items() if on]
    # These three depend on the clock or on crowd reports, so Python makes the final decision.
    decided_here = open_now or fee or min_rating
    rows = repo.nearby(lat, lng, radius_meters, filters, NO_CAP if decided_here else CANDIDATE_CAP)
    if filters or len(rows) >= CANDIDATE_CAP:
        total_in_radius = repo.count_nearby(lat, lng, radius_meters)
    else:
        total_in_radius = len(rows)
    for t in rows:
        t["open_now"] = is_open(t["opening_hours"])
    checks = [
        (open_now, lambda t: t["open_now"] is True),
        (fee is not None, lambda t: t["fee"]["status"] == fee),
        (min_rating is not None, lambda t: (t["cleanliness"]["score"] or 0) >= (min_rating or 0)),
    ]
    for active, ok in checks:
        if active:
            rows = [t for t in rows if ok(t)]
    rows = rows[:limit]
    for t in rows:
        t["distance_km"] = round(t["distance_m"] / 1000, 2)
        t["distance_label"] = format_distance(t["distance_m"])
    return {"origin": {"lat": lat, "lng": lng}, "radius_meters": radius_meters,
            "total_in_radius": total_in_radius, "count": len(rows), "results": rows}


ToiletId = Annotated[int, PathParam(ge=-2**63, le=2**63 - 1)]  # what a database id column can hold


@app.get("/api/toilets/{toilet_id}")
def toilet_detail(toilet_id: ToiletId):
    t = repo.get(toilet_id)
    if not t:
        raise HTTPException(404, "Toilet not found")
    t["open_now"] = is_open(t["opening_hours"])
    t["recent_reviews"] = repo.recent_reviews(toilet_id)
    return t


# ---------------------------------------------------------------------------
# Crowd submissions: cleanliness rating and/or fee update in one tap
# ---------------------------------------------------------------------------
class Report(BaseModel):
    rating: Optional[int] = Field(None, ge=1, le=5)
    comment: Optional[str] = Field(None, max_length=280)
    fee_status: Optional[Literal["free", "paid"]] = None
    fee_amount_inr: Optional[float] = Field(None, ge=0, le=100)
    reporter_lat: Optional[float] = Field(None, ge=-90, le=90)
    reporter_lng: Optional[float] = Field(None, ge=-180, le=180)
    form_elapsed_ms: int = Field(0, ge=0)
    website: Optional[str] = None  # honeypot: humans never see/fill it

    @field_validator("comment")
    @classmethod
    def clean_comment(cls, v):
        if v is None:
            return None
        v = " ".join(UNSTORABLE_RE.sub("", v).split())
        if URL_RE.search(v):
            raise ValueError("Links are not allowed in comments")
        return v or None


# Held from the "already rated?" check to the insert, so that a double tap (two requests at
# the same moment) can't store two ratings. Per process, like the rate limiter.
submit_lock = threading.Lock()


@app.post("/api/toilets/{toilet_id}/reports", status_code=201)
def submit_report(toilet_id: ToiletId, body: Report, request: Request):
    if body.website:  # bot filled the honeypot: pretend success, store nothing
        return {"ok": True}
    if body.rating is None and body.fee_status is None:
        raise HTTPException(400, "Send a rating, a fee update, or both")
    if body.form_elapsed_ms < settings.min_form_seconds * 1000:
        raise HTTPException(400, "That was quick! Please try again.")
    t = repo.get(toilet_id)
    if not t:
        raise HTTPException(404, "Toilet not found")

    who = reporter_hash(request)
    since = cooldown_since(settings.review_cooldown_hours)
    near = (body.reporter_lat is not None and body.reporter_lng is not None and
            haversine_m(body.reporter_lat, body.reporter_lng, t["lat"], t["lng"]) <= settings.near_toilet_m)
    is_free = None if body.fee_status is None else body.fee_status == "free"
    with submit_lock:
        if body.rating is not None and repo.has_recent_review(who, toilet_id, since):
            raise HTTPException(409, "You already rated this toilet today. Thanks!")
        if body.fee_status is not None and repo.has_recent_fee_report(who, toilet_id, since):
            raise HTTPException(409, "You already updated the fee for this toilet today.")

        allowed, retry = limiter.hit(who)
        if not allowed:
            return JSONResponse({"detail": "Too many submissions. Please try again later."},
                                status_code=429, headers={"Retry-After": str(retry)})
        repo.add_submission(toilet_id, who, near, body.rating, body.comment if body.rating else None,
                            is_free, None if is_free else body.fee_amount_inr)
    return {"ok": True, "counted_as_nearby": near, "toilet": repo.get(toilet_id)}


# ---------------------------------------------------------------------------
# Static PWA
# ---------------------------------------------------------------------------
WEB = ROOT / "web"


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    # Served from the root so its scope covers the whole app.
    return FileResponse(WEB / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
