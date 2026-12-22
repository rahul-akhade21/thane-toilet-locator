"""Cleanliness score and free/paid consensus."""
from datetime import datetime, timedelta, timezone

import pytest

from app.rating import cleanliness, decay, fee_consensus

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
PRIOR = dict(now=NOW, prior_mean=3.0, prior_weight=2.0, half_life=90)


def review(rating, days=0.0, near=True):
    return {"rating": rating, "created_at": (NOW - timedelta(days=days)).isoformat(), "near_toilet": near}


def vote(free, days=0.0, near=True, amount=None):
    return {"is_free": free, "fee_amount_inr": amount, "created_at": (NOW - timedelta(days=days)).isoformat(),
            "near_toilet": near}


def consensus(reports, status="unknown", verified=False, amount=None):
    return fee_consensus(status, amount, verified, reports, now=NOW, half_life=60, threshold=0.65)


# ------------------------------------------------------------------ cleanliness
def test_no_reviews_means_no_score():
    c = cleanliness([], **PRIOR)
    assert (c.score, c.review_count, c.last_review_at) == (None, 0, None)


@pytest.mark.parametrize("rating,score", [(5, 3.7), (4, 3.3), (3, 3.0), (2, 2.7), (1, 2.3)])
def test_cold_start_is_pulled_towards_the_prior(rating, score):
    assert cleanliness([review(rating)], **PRIOR).score == score      # (2*3 + rating) / 3


def test_many_reviews_outweigh_the_prior():
    assert cleanliness([review(5)] * 100, **PRIOR).score == 5.0


def test_ninety_day_half_life():
    assert [decay(d, 90) for d in (0, 90, 180)] == [1.0, 0.5, 0.25]
    assert decay(365, 90) == pytest.approx(0.06, abs=0.001)
    assert cleanliness([review(5, days=90)], **PRIOR).score == 3.4     # (6 + 0.5*5) / 2.5
    assert cleanliness([review(5, days=90)], **PRIOR).effective_weight == 0.5


def test_far_away_reviews_count_half():
    assert cleanliness([review(5, near=False)], **PRIOR).effective_weight == 0.5
    assert cleanliness([review(5, near=False)], **PRIOR).score == cleanliness([review(5, days=90)], **PRIOR).score
    assert cleanliness([review(5, days=90, near=False)], **PRIOR).effective_weight == 0.25


def test_future_timestamps_do_not_gain_weight():
    assert cleanliness([review(5, days=-30)], **PRIOR).effective_weight == 1.0


@pytest.mark.parametrize("metres,near", [(0, True), (299, True), (301, False), (5000, False)])
def test_near_means_within_300_metres(api, add, repo, metres, near):
    from conftest import LAT, LNG, make_row
    from app.geo import EARTH_RADIUS_M
    [tid] = add(make_row("a"))
    lat = LAT + metres / (EARTH_RADIUS_M * 3.141592653589793 / 180)
    r = api.post(f"/api/toilets/{tid}/reports",
                 json={"rating": 5, "form_elapsed_ms": 5000, "reporter_lat": lat, "reporter_lng": LNG})
    assert r.json()["counted_as_nearby"] is near
    assert r.json()["toilet"]["cleanliness"]["score"] == (3.7 if near else 3.4)


# ------------------------------------------------------------------ fee consensus
@pytest.mark.parametrize("free,paid,status", [
    (13, 7, "free"),         # 0.65 exactly
    (129, 71, "disputed"),   # 0.645
    (1, 1, "disputed"),      # 0.50
    (71, 129, "disputed"),   # 0.355
    (7, 13, "paid"),         # 0.35 exactly
    (0, 1, "paid"), (1, 0, "free"),
])
def test_consensus_thresholds(free, paid, status):
    c = consensus([vote(True)] * free + [vote(False)] * paid)
    assert c.status == status and c.report_count == free + paid


def test_no_information_is_unknown():
    c = consensus([])
    assert (c.status, c.free_share, c.report_count) == ("unknown", None, 0)


def test_catalogue_value_is_one_vote_or_two_if_verified():
    assert consensus([vote(False)], status="free").status == "disputed"                  # 1 against 1
    assert consensus([vote(False)], status="free", verified=True).status == "free"       # 2 against 1
    assert consensus([vote(False)] * 2, status="free").status == "paid"                  # 1 against 2


def test_old_and_far_away_fee_reports_count_less():
    assert consensus([vote(True), vote(False, days=60)]).free_share == 0.67
    assert consensus([vote(True), vote(False, near=False)]).status == "free"


def test_fee_amount_is_the_latest_paid_report():
    reports = [vote(False, days=9, amount=10), vote(False, days=1, amount=5), vote(False, days=0)]
    assert consensus(reports).fee_amount_inr == 5
    assert consensus([vote(False)], status="paid", amount=2).fee_amount_inr == 2
