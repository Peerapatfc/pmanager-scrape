"""Tests for the pure decision logic in main_auto_bid.py."""

from datetime import datetime, timezone

import main_auto_bid as ab

BASE = dict(asking=0, bids=0, bids_avg=0, funds=115_731_850, committed=0,
            wages_sum=10_336_400, wage_roof=12_880_000, min_wage=388_543)


def test_daytrade_range_matches_extension():
    # Alajos Tokei on the site: ETV 26.396.100 -> 8.447.000 - 10.031.000
    assert ab.daytrade_range(26_396_100) == (8_447_000, 10_031_000)


def test_bids_low_end_when_other_bids_are_cheap():
    bid, _ = ab.decide(etv=26_396_100, **{**BASE, "bids": 3, "bids_avg": 3_100_200})
    assert bid == 8_447_000


def test_skips_when_average_above_max():
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 3, "bids_avg": 12_000_000})
    assert bid is None and "bids average" in why


def test_no_bids_is_skipped():
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 0})
    assert bid is None and why == "no bids yet"


def test_asking_above_low_is_used_and_above_high_skipped():
    bid, _ = ab.decide(etv=26_396_100, **{**BASE, "bids": 1, "asking": 9_000_000})
    assert bid == 9_000_000
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 1, "asking": 11_000_000})
    assert bid is None and "asking" in why


def test_funds_and_wage_roof():
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 1, "committed": 110_000_000})
    assert bid is None and "funds" in why
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 1, "wages_sum": 12_800_000})
    assert bid is None and "wage roof" in why


def test_parse_db_deadline_reads_naive_as_lisbon():
    # December: Lisbon is UTC+0
    assert ab.parse_db_deadline("2026-12-05 13:29:00") == datetime(2026, 12, 5, 13, 29, tzinfo=timezone.utc)
    # Summer: UTC+1
    assert ab.parse_db_deadline("2026-07-05 13:29:00") == datetime(2026, 7, 5, 12, 29, tzinfo=timezone.utc)
    assert ab.parse_db_deadline("Today at 10:19") is None


def test_hours_left_and_num_after():
    assert ab.hours_left("DEADLINE\n6 hours 49 minutes\nToday at 23:20") == 6 + 49 / 60
    assert ab.num_after("Available Funds 115.731.850 baht", "Available Funds") == 115_731_850
