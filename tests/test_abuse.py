"""Spam and abuse guards on POST /api/toilets/{id}/reports."""
import threading
import time

import pytest
from conftest import make_row

from app.ratelimit import SlidingWindowLimiter

GOOD = {"rating": 4, "form_elapsed_ms": 5000}


@pytest.fixture
def ids(add):
    return add(*(make_row(f"t{i}") for i in range(8)))


@pytest.fixture
def send(api):
    def _send(toilet_id, ua="phone", **body):
        return api.post(f"/api/toilets/{toilet_id}/reports", json={**GOOD, **body}, headers={"User-Agent": ua})
    return _send


def stored(repo):
    c = repo._conn()
    return tuple(c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("toilet_reviews", "fee_reports"))


# ------------------------------------------------------------------ bots
def test_honeypot_pretends_to_succeed_and_stores_nothing(send, repo, ids):
    r = send(ids[0], website="http://spam.example", fee_status="free")
    assert r.is_success and r.json() == {"ok": True}
    assert stored(repo) == (0, 0)
    assert send(ids[0]).status_code == 201       # and it doesn't use up the visitor's turn


@pytest.mark.parametrize("ms,code", [(0, 400), (999, 400), (1000, 201)])
def test_too_fast_submissions_are_rejected(send, repo, ids, ms, code):    # MIN_FORM_SECONDS=1 in tests
    assert send(ids[0], form_elapsed_ms=ms).status_code == code
    assert stored(repo) == (int(code == 201), 0)


def test_missing_form_time_counts_as_too_fast(api, ids):
    assert api.post(f"/api/toilets/{ids[0]}/reports", json={"rating": 4}).status_code == 400


# ------------------------------------------------------------------ one report per day
def test_second_rating_within_24_hours_is_rejected(send, repo, ids):
    assert send(ids[0]).status_code == 201
    assert send(ids[0], rating=1).status_code == 409
    assert send(ids[1]).status_code == 201                       # another toilet is fine
    assert send(ids[0], ua="someone else").status_code == 201    # so is another person
    assert stored(repo) == (3, 0)


@pytest.mark.parametrize("age,code", [("-23 hours", 409), ("-25 hours", 201)])
def test_rating_again_is_allowed_after_24_hours(send, repo, ids, age, code):
    send(ids[0])
    with repo._conn() as c:
        c.execute("UPDATE toilet_reviews SET created_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?)", (age,))
    assert send(ids[0]).status_code == code


def test_rating_and_fee_have_separate_daily_limits(send, ids):
    assert send(ids[0]).status_code == 201
    assert send(ids[0], rating=None, fee_status="paid").status_code == 201
    assert send(ids[0], rating=None, fee_status="free").status_code == 409


def test_double_tap_stores_one_rating(send, repo, ids, monkeypatch):
    """Two identical requests at the same moment must not both pass the 24-hour check."""
    real = repo.has_recent_review

    def slow_check(*args):
        seen = real(*args)
        time.sleep(0.1)
        return seen
    monkeypatch.setattr(repo, "has_recent_review", slow_check)
    codes = []
    threads = [threading.Thread(target=lambda: codes.append(send(ids[0]).status_code)) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(codes) == [201, 409, 409] and stored(repo) == (1, 0)


# ------------------------------------------------------------------ rate limit
def test_sixth_submission_in_ten_minutes_is_blocked(send, repo, ids):
    assert [send(i).status_code for i in ids[:6]] == [201] * 5 + [429]
    r = send(ids[6])
    assert r.status_code == 429 and 0 < int(r.headers["Retry-After"]) <= 601
    assert stored(repo) == (5, 0)
    assert send(ids[6], ua="someone else").status_code == 201


def test_window_slides():
    limiter = SlidingWindowLimiter(5, 600)
    assert all(limiter.hit("a", now=t)[0] for t in (0, 100, 200, 300, 400))
    assert limiter.hit("a", now=500) == (False, 101)
    assert limiter.hit("a", now=601)[0]            # the hit at t=0 has expired
    assert not limiter.hit("a", now=602)[0]        # the one at t=100 has not
    assert limiter.hit("b", now=602)[0]


def test_limiter_forgets_old_reporters():
    limiter = SlidingWindowLimiter(5, 600)
    limiter.MAX_KEYS = 100
    for i in range(500):
        limiter.hit(f"visitor-{i}", now=i * 10)
    assert len(limiter._hits) <= 101
    assert limiter.hit("visitor-499", now=5000)[0] and len(limiter._hits["visitor-499"]) == 2


def test_raw_ip_is_never_stored(send, repo, ids):
    send(ids[0])
    [who] = repo._conn().execute("SELECT reporter_hash FROM toilet_reviews").fetchone()
    assert len(who) == 32 and int(who, 16) and "testclient" not in who


# ------------------------------------------------------------------ comments
@pytest.mark.parametrize("length,code", [(280, 201), (281, 422)])
def test_comment_length_limit(send, repo, ids, length, code):
    assert send(ids[0], comment="x" * length).status_code == code
    assert stored(repo) == (int(code == 201), 0)


@pytest.mark.parametrize("comment", ["see https://a.b", "HTTP://A.B", "www.spam", "buy at spam.com", "spam.in now",
                                     "spam.net", "spam.xyz", "t.me/spam", "bit.ly/abc", "https://a\n.b"])
def test_links_in_comments_are_rejected(send, repo, ids, comment):
    r = send(ids[0], comment=comment)
    assert r.status_code == 422 and "Links are not allowed" in r.json()["detail"][0]["msg"]
    assert stored(repo) == (0, 0)


@pytest.mark.parametrize("comment", ["Clean. Soap and water available.", "Rs.5 only", "4.5 stars", "स्वच्छ आहे 👍",
                                     "Open 6.30 a.m./p.m.", "men/women separate"])
def test_ordinary_comments_are_accepted(send, api, ids, comment):
    assert send(ids[0], comment=comment).status_code == 201
    assert api.get(f"/api/toilets/{ids[0]}").json()["recent_reviews"][0]["comment"] == comment


@pytest.mark.parametrize("raw,saved", [("a\x00b", "ab"), (" two\n\n lines ", "two lines"),
                                       ("\x00", None), ("   ", None)])
def test_unstorable_characters_are_removed(api, ids, raw, saved):
    import json
    r = api.post(f"/api/toilets/{ids[0]}/reports", content=json.dumps({**GOOD, "comment": raw}),
                 headers={"Content-Type": "application/json"})
    assert r.status_code == 201
    assert api.get(f"/api/toilets/{ids[0]}").json()["recent_reviews"][0]["comment"] == saved


def test_hidden_reviews_do_not_count(send, api, repo, ids):
    send(ids[0], comment="rude")
    with repo._conn() as c:
        c.execute("UPDATE toilet_reviews SET is_hidden = 1")
    t = api.get(f"/api/toilets/{ids[0]}").json()
    assert t["recent_reviews"] == [] and t["cleanliness"]["review_count"] == 0
