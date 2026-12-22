"""Shared test setup. The environment is set before any test module imports the app,
because app.config reads it once at import time."""
import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

_tmp = tempfile.TemporaryDirectory(prefix="toilet-tests-")
os.environ.update(DATABASE_URL=f"sqlite:///{_tmp.name}/test.db", MIN_FORM_SECONDS="1", RATE_LIMIT_MAX="3",
                  SEED_CSV="", TRUST_PROXY_HEADERS="false")

# A test point in Dadar, Mumbai.
LAT, LNG = 19.0186, 72.8424


def make_row(key: str, lat: float = LAT, lng: float = LNG, **fields) -> dict:
    from app.seed import parse
    row = {"source_key": key, "source": "osm", "name": key, "lat": str(lat), "lng": str(lng), "access": "public"}
    return parse({**row, **{k: str(v) for k, v in fields.items()}})


@pytest.fixture
def repo(tmp_path):
    """An empty SQLite database, new for every test."""
    from app.db import SQLiteRepo
    return SQLiteRepo(str(tmp_path / "t.db"))


@pytest.fixture
def api(repo, monkeypatch):
    """The real app on an empty database with the production rate limit (5 per 10 minutes).
    Server errors come back as 500 responses, as they would in production."""
    from fastapi.testclient import TestClient

    import app.main as main
    from app.ratelimit import SlidingWindowLimiter
    monkeypatch.setattr(main, "repo", repo)
    monkeypatch.setattr(main, "limiter", SlidingWindowLimiter(5, 600))
    return TestClient(main.app, raise_server_exceptions=False)


@pytest.fixture
def add(repo):
    """add(row, row, ...) stores toilets and returns their ids in the same order."""
    from app.seed import upsert

    def _add(*rows):
        upsert(repo, list(rows), deactivate_missing=False)
        ids = dict(repo._conn().execute("SELECT source_key, id FROM toilets").fetchall())
        return [ids[r["source_key"]] for r in rows]
    return _add
