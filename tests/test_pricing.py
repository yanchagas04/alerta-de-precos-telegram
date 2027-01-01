from datetime import UTC, datetime
from decimal import Decimal as D

import pytest

from app.pricing import (
    PricePoint,
    Verdict,
    compute_savings,
    compute_stats,
    judge,
    percent_diff,
)


def history(*prices):
    return compute_stats(
        [PricePoint(D(p), datetime(2026, 1, i, tzinfo=UTC)) for i, p in enumerate(prices, 1)]
    )


def test_stats():
    stats = history(100, 80, 120, 80)
    assert (stats.lowest.price, stats.lowest.date.day) == (80, 4)
    assert (stats.highest.price, stats.highest.date.day) == (120, 3)
    assert (stats.latest.price, stats.average) == (80, D("95.00"))
    assert history() is None


@pytest.mark.parametrize(
    ("price", "past", "verdict"),
    [
        (100, (), Verdict.FIRST_RECORD),
        (79, (80, 120), Verdict.WORTH_IT),
        (80, (80, 120), Verdict.WORTH_IT),
        (81, (80, 120), Verdict.CONSIDER),
        (120, (80, 120), Verdict.AVOID),
        (130, (80, 120), Verdict.AVOID),
        (100, (100,), Verdict.WORTH_IT),
    ],
)
def test_judge(price, past, verdict):
    assert judge(D(price), history(*past)) is verdict


def test_savings_and_percent():
    assert compute_savings(D(80), history(100, 120)) == D("30.00")
    assert compute_savings(D(150), history(100, 120)) == D("-40.00")
    assert compute_savings(D(150), None) is None
    assert percent_diff(D(90), D(100)) == D("-10.0")
