"""Tests for the pure decision logic in main_auto_bid.py."""

import random
from datetime import date, datetime, timezone
from unittest.mock import MagicMock

import pytest

import main_auto_bid as ab


class Fixed3Pct:
    """Stand-in for ``random``: the margin is always 3%."""

    @staticmethod
    def uniform(a, b):
        return 0.03


BASE = dict(rng=Fixed3Pct, asking=0, bids=0, bids_avg=0, funds=115_731_850, committed=0,
            wages_sum=10_336_400, wage_roof=12_880_000, min_wage=388_543)


def test_daytrade_range_matches_extension():
    # Alajos Tokei on the site: ETV 26.396.100 -> 8.447.000 - 10.031.000
    assert ab.daytrade_range(26_396_100) == (8_447_000, 10_031_000)


def test_max_bid_is_55_percent_of_the_etv():
    assert ab.max_bid(26_396_100) == 14_518_000


def test_bids_bids_times_average_when_below_the_highest_bid():
    # asking 0: 3 bids x 3,100,200 less the other two at the 50,000 minimum = 9,200,600; -> 9,201,000 (no margin on top)
    bid, _ = ab.decide(etv=26_396_100, **{**BASE, "bids": 3, "bids_avg": 3_100_200})
    assert bid == 9_201_000


def test_others_highest_possible_bid_leaves_the_others_at_the_asking_price():
    # 2 bids averaging 6M, asking 5M: the other one bid at least 5M, so the best is at most 12M - 5M = 7M
    bid, _ = ab.decide(etv=40_000_000, **{**BASE, "asking": 5_000_000, "bids": 2, "bids_avg": 6_000_000})
    assert bid == 7_000_000
    # 4 bids: 24M - 3 x 5M = 9M
    bid, _ = ab.decide(etv=40_000_000, **{**BASE, "asking": 5_000_000, "bids": 4, "bids_avg": 6_000_000})
    assert bid == 9_000_000


def test_no_random_margin_when_others_have_bid():
    for _ in range(20):
        bid, _ = ab.decide(etv=ETV_MAX_7_5M, **{**BASE, "rng": random, "bids": 2, "bids_avg": 1_500_000})
        assert bid == 2_950_000


# ETV 19,736,842 -> day-trade range 6,316,000 - 7,500,000, highest bid 7,895,000
ETV_MAX_7_5M = 19_736_842


def test_bid_is_capped_at_the_highest_bid():
    # 2 bids x 6,000,000 = 12,000,000 - 50,000 is above 55% of the ETV -> bid 10,855,000
    bid, _ = ab.decide(etv=ETV_MAX_7_5M, **{**BASE, "bids": 2, "bids_avg": 6_000_000})
    assert bid == 10_855_000


def test_bids_a_little_over_even_when_under_the_range():
    # 2 bids x 1,500,000 - 50,000 = 2,950,000, even though that is under the range's low end
    bid, _ = ab.decide(etv=ETV_MAX_7_5M, **{**BASE, "bids": 2, "bids_avg": 1_500_000})
    assert bid == 2_950_000


def test_never_bids_below_the_asking_price():
    # 2 x 400,000 - 890,000 is below zero, and the page asks 890,000
    bid, _ = ab.decide(etv=ETV_MAX_7_5M, **{**BASE, "bids": 2, "bids_avg": 400_000, "asking": 890_000})
    assert bid == 890_000


def test_unreadable_average_is_skipped():
    bid, why = ab.decide(etv=ETV_MAX_7_5M, **{**BASE, "bids": 2, "bids_avg": 0})
    assert bid is None and "average" in why


def test_skips_when_average_above_max():
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 3, "bids_avg": 15_000_000})
    assert bid is None and "bids average" in why


def test_no_bids_opens_at_asking_plus_random_margin():
    bid, _ = ab.decide(etv=26_396_100, **{**BASE, "bids": 0, "asking": 2_000_000})
    assert bid == 2_060_000  # +3%


def test_no_bids_and_zero_asking_opens_at_minimum_bid_plus_random_margin():
    bid, _ = ab.decide(etv=26_396_100, **{**BASE, "bids": 0, "asking": 0})
    assert bid == 51_500  # 50,000 +3%


def test_asking_up_to_the_highest_bid_is_used_and_above_it_skipped():
    # ETV 26,396,100: highest bid 14,518,000. Others' average is never below the asking price.
    bid, _ = ab.decide(etv=26_396_100, **{**BASE, "bids": 1, "bids_avg": 13_000_000, "asking": 13_000_000})
    assert bid == 13_000_000  # the only other bid is at most the asking price
    bid, _ = ab.decide(etv=26_396_100, **{**BASE, "bids": 2, "bids_avg": 14_000_000, "asking": 13_000_000})
    assert bid == 14_518_000  # 28M - 13M = 15M is over the highest bid -> capped
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 1, "bids_avg": 14_600_000, "asking": 14_600_000})
    assert bid is None and "highest bid" in why


def test_funds_and_wage_roof():
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 1, "bids_avg": 5_000_000, "committed": 112_000_000})
    assert bid is None and "funds" in why
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 1, "bids_avg": 5_000_000, "wages_sum": 12_800_000})
    assert bid is None and "wage roof" in why


def test_parse_db_deadline_reads_naive_as_lisbon():
    # December: Lisbon is UTC+0
    assert ab.parse_db_deadline("2026-12-05 13:29:00") == datetime(2026, 12, 5, 13, 29, tzinfo=timezone.utc)
    # Summer: UTC+1
    assert ab.parse_db_deadline("2026-07-05 13:29:00") == datetime(2026, 7, 5, 12, 29, tzinfo=timezone.utc)
    assert ab.parse_db_deadline("Today at 10:19") is None


def test_hours_left_and_num_after():
    assert ab.hours_left("DEADLINE\n6 hours 49 minutes\nToday at 23:20") == 6 + 49 / 60
    assert ab.hours_left("DEADLINE\n35 minutes\nToday at 23:20") == 35 / 60
    assert ab.num_after("Available Funds 115.731.850 baht", "Available Funds") == 115_731_850


def test_etv_must_be_above_the_minimum():
    for etv in (10_000_000, 9_999_000):
        bid, why = ab.decide(etv=etv, **{**BASE, "bids": 2, "bids_avg": 1_000_000})
        assert bid is None and "not above" in why
    bid, _ = ab.decide(etv=10_001_000, **{**BASE, "bids": 2, "bids_avg": 1_000_000})
    assert bid is not None


def test_no_upper_limit_on_the_etv_or_the_bid():
    # 2 x 60M - 50,000 = 119.95M: only the funds limit it
    bid, _ = ab.decide(etv=300_000_000, **{**BASE, "funds": 600_000_000, "bids": 2, "bids_avg": 60_000_000})
    assert bid == 119_950_000


def test_skips_when_bid_above_funds():
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 3, "bids_avg": 3_100_200, "funds": 8_000_000})
    assert bid is None and "funds" in why


def test_three_transfers_in_a_year_are_enough():
    assert ab.MIN_SALES_365 == 3


def test_young_low_potential_is_skipped():
    assert ab.skip_young_low_potential(18, "Low")
    assert ab.skip_young_low_potential(19, "Passable")
    assert ab.skip_young_low_potential(17, None)  # unknown potential
    assert ab.skip_young_low_potential(17, "??")
    assert not ab.skip_young_low_potential(19, "Good")
    assert not ab.skip_young_low_potential(18, "Very Good")
    assert not ab.skip_young_low_potential(20, "Low")  # 20 and over is not checked
    assert not ab.skip_young_low_potential(None, "Low")


def fake_listings(monkeypatch, rows):
    class Query:
        data = rows

        def select(self, *a): return self
        def gt(self, *a): return self
        def order(self, *a): return self
        def range(self, *a): return self
        def execute(self): return self

    class FakeDb:
        client = type("C", (), {"table": lambda self, name: Query()})()

    monkeypatch.setattr(ab, "SupabaseManager", FakeDb)


def test_candidates_need_1m_of_room_under_the_ceiling_most_room_first(monkeypatch):
    # ETV 20M -> highest bid 11M
    base = {"age": 25, "potential": "Good", "estimated_value": 20_000_000, "deadline": "2026-12-09 12:30:00"}
    fake_listings(monkeypatch, [
        {**base, "name": "Tight", "asking_price": 10_000_000},  # 1M of room: kept
        {**base, "name": "Over", "asking_price": 10_000_001},
        {**base, "name": "Roomy", "asking_price": 0},
    ])
    out = ab.candidates(datetime(2026, 12, 9, 12, 16, tzinfo=timezone.utc))
    assert [(r["name"], r["room"]) for r in out] == [("Roomy", 11_000_000), ("Tight", 1_000_000)]


def test_candidates_logs_young_skip_only_inside_the_window(monkeypatch, caplog):
    # Game clock = UTC in December, so naive deadlines below are UTC.
    base = {"estimated_value": 20_000_000, "asking_price": 0, "potential": "Low"}
    fake_listings(monkeypatch, [
        {**base, "name": "Later", "age": 17, "deadline": "2026-12-09 15:53:00"},
        {**base, "name": "Young", "age": 17, "deadline": "2026-12-09 12:30:00"},
        {**base, "name": "Buy", "age": 25, "deadline": "2026-12-09 12:40:00"},
    ])
    caplog.set_level("INFO")
    out = ab.candidates(datetime(2026, 12, 9, 12, 16, tzinfo=timezone.utc))
    assert [r["name"] for r in out] == ["Buy"]
    assert "Young: skip" in caplog.text and "Later" not in caplog.text


def test_check_mode_writes_output_and_never_opens_a_browser(monkeypatch, tmp_path):
    out = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setattr(ab.config, "validate", lambda: None)
    def no_browser(**kwargs):
        raise AssertionError("browser started in check mode")

    monkeypatch.setattr(ab, "BaseScraper", no_browser)
    for todo, want in (([], "found=false"), ([{"name": "Buy"}], "found=true")):
        monkeypatch.setattr(ab, "candidates", lambda now, todo=todo: todo)
        out.write_text("")
        ab.main(check=True)
        assert out.read_text().strip() == want


DAVID = """LAST 10 TRANSFERS
PLAYER VALUE DATE
Unknown 106.250.000 baht 12/03/2023
Unknown 100.000 baht 03/01/2022
Unknown 41.250.000 baht 01/05/2015
STATS
Average of Last 10
15.936.250 baht
Average in last 365 days
0 baht"""


def test_recent_sales_from_transfer_compare_page():
    assert ab.recent_sales(DAVID, date(2026, 12, 4)) == []  # nothing in the last year
    assert ab.recent_sales(DAVID, date(2023, 12, 4)) == [106_250_000]
    assert ab.recent_sales("no list here", date(2026, 12, 4)) is None


def test_missing_asking_price_is_skipped():
    bid, why = ab.decide(etv=26_396_100, **{**BASE, "bids": 2, "bids_avg": 3_000_000, "asking": None})
    assert bid is None and "asking price not readable" in why


def test_zero_asking_price_is_a_real_price():
    # asking 0 baht is readable, not "missing": 3 bids averaging 15M on ETV 46,782,050 -> capped at the highest bid
    bid, _ = ab.decide(etv=46_782_050, **{**BASE, "funds": 263_433_900, "asking": 0, "bids": 3, "bids_avg": 15_000_000})
    assert bid == 25_730_000


class FakeNegotiationPage:
    """Playwright page stand-in: each ``goto`` serves the next HTML in ``bodies``."""

    def __init__(self, *bodies, moved_to=None):
        self.bodies, self.moved_to, self.loads, self.url = list(bodies), moved_to, 0, ""

    def goto(self, url):
        self.loads += 1
        self.url = self.moved_to or url
        self.html = self.bodies[min(self.loads, len(self.bodies)) - 1]

    def wait_for_load_state(self, state):
        pass

    def inner_text(self, selector):
        return self.html

    def content(self):
        return self.html

    def title(self):
        return "PManager"


NEGOTIATION_URL = "https://www.pmanager.org/comprar_jog_lista.asp?jg_id=1"
WITH_ETV = "<span>Estimated Transfer Value</span><b>3.939.500 baht</b>"


def fake_page_reading(monkeypatch, waits):
    """Only the retry logic is under test here, so the HTML parsing is replaced; ``waits`` collects the sleeps."""
    monkeypatch.setattr(ab.time, "sleep", waits.append)
    monkeypatch.setattr(ab, "BeautifulSoup", lambda html, parser: html)
    monkeypatch.setattr(ab, "read_stat", lambda soup, label: "x" if label in soup else None)


def test_load_negotiation_reads_a_good_page_once(monkeypatch):
    waits = []
    fake_page_reading(monkeypatch, waits)
    page = FakeNegotiationPage(WITH_ETV)
    text, _ = ab.load_negotiation(page, NEGOTIATION_URL, "Rui Belo")
    assert text == WITH_ETV and page.loads == 1 and waits == []


def test_load_negotiation_retries_a_page_without_figures(monkeypatch):
    waits = []
    fake_page_reading(monkeypatch, waits)
    page = FakeNegotiationPage("Too many requests", WITH_ETV)
    text, _ = ab.load_negotiation(page, NEGOTIATION_URL, "Rui Belo")
    assert text == WITH_ETV and page.loads == 2 and waits == [ab.PAGE_RETRY_WAIT]


def test_load_negotiation_gives_up_after_one_retry(monkeypatch):
    fake_page_reading(monkeypatch, [])
    page = FakeNegotiationPage("Too many requests")
    assert ab.load_negotiation(page, NEGOTIATION_URL, "Rui Belo") is None and page.loads == 2


def test_load_negotiation_does_not_retry_a_page_that_moved(monkeypatch):
    fake_page_reading(monkeypatch, [])
    page = FakeNegotiationPage("x", moved_to="https://www.pmanager.org/default.asp")
    assert ab.load_negotiation(page, NEGOTIATION_URL, "Rui Belo") is None and page.loads == 1


def sales(bids, *ratios):
    return [{"bids_count": bids, "bids_avg": 1_000_000, "sale_price": round(r * 1_000_000)} for r in ratios]


def test_sale_ratios_are_the_90th_percentile_per_bid_group():
    rows = sales(1, *[1.0] * 9, 1.1) + sales(2, *[1.0] * 5) + sales(3, *[1.2] * 5) + sales(6, *[2.0] * 9)
    rows += [{"bids_count": 0, "bids_avg": 0, "sale_price": 5}, {"bids_count": 5, "bids_avg": None, "sale_price": 5}]
    got = ab.sale_ratios(rows)
    assert got["1"] == pytest.approx(1.01)  # interpolated like percentile_cont
    assert got["2-3"] == pytest.approx(1.2)
    assert "4+" not in got  # 9 sales are too few to go by


def test_past_sales_lower_the_estimate_of_the_best_other_bid():
    # Ambrogio Giannini on the site: 6 bids, average 900,400, asking 0. x2.15 = 1,935,860 -> 1,936,000. He has no minimum price.
    args = {**BASE, "bids": 6, "bids_avg": 900_400}
    bid, why = ab.decide(etv=11_343_550, **args, ratios={"4+ no-min": 2.15})
    assert bid == 1_936_000 and "past sales" in why


def test_past_sales_never_raise_the_bid_and_missing_group_keeps_the_formula():
    args = {**BASE, "bids": 2, "bids_avg": 1_500_000}
    assert ab.decide(etv=ETV_MAX_7_5M, **args, ratios={"2-3 no-min": 3.0})[0] == 2_950_000
    assert ab.decide(etv=ETV_MAX_7_5M, **args, ratios={"4+ no-min": 1.0})[0] == 2_950_000


def test_listings_with_and_without_a_minimum_price_have_their_own_ratios():
    def rows(asking, ratio):
        return [{**r, "asking_price": asking} for r in sales(2, *[ratio] * 10)]

    ratios = ab.sale_ratios(rows(1_000_000, 1.1) + rows(0, 1.7) + rows(50_000, 1.7))
    assert ab.ratio_for(ratios, 2, asking=1_000_000) == pytest.approx(1.1)
    assert ab.ratio_for(ratios, 2, asking=0) == pytest.approx(1.7)
    assert ab.ratio_for(ratios, 2, asking=50_000) == pytest.approx(1.7)
    # no sales without a minimum: the formula alone, not the ratio of the listings that have one
    assert ab.ratio_for(ab.sale_ratios(rows(1_000_000, 1.1)), 2, asking=0) is None
    # decide() picks the group by the asking price on the page
    bid, _ = ab.decide(etv=40_000_000, **{**BASE, "bids": 2, "bids_avg": 3_000_000}, ratios=ratios)
    assert bid == 5_100_000  # 3M x 1.7 = 5.1M
    bid, _ = ab.decide(etv=40_000_000, **{**BASE, "asking": 1_000_000, "bids": 2, "bids_avg": 3_000_000}, ratios=ratios)
    assert bid == 3_300_000  # 3M x 1.1 = 3.3M


def test_load_sale_ratios_reads_every_page(monkeypatch):
    rows = sales(2, *[1.1] * 1500)

    class Query:
        def select(self, *a): return self
        def eq(self, *a): return self
        def order(self, *a): return self
        def range(self, start, end):
            self.data = rows[start:end + 1]
            return self
        def execute(self): return self

    seen = []
    monkeypatch.setattr(ab, "sale_ratios", lambda got: seen.append(len(got)) or {})
    monkeypatch.setattr(ab, "SupabaseManager", lambda: type("Db", (), {"client": type("C", (), {"table": lambda s, n: Query()})()})())
    ab.load_sale_ratios()
    assert seen == [1500]


def test_load_sale_ratios_falls_back_to_the_formula_when_the_database_fails(monkeypatch):
    def broken():
        raise RuntimeError("down")

    monkeypatch.setattr(ab, "SupabaseManager", broken)
    assert ab.load_sale_ratios() == {}


def test_ratio_uses_the_exact_number_of_bids_once_it_has_enough_sales():
    def sales(bids, ratio, n):
        return [{"bids_count": bids, "bids_avg": 1_000_000, "sale_price": ratio * 1_000_000}] * n

    ratios = ab.sale_ratios(sales(4, 1.2, 10) + sales(5, 3.0, 9) + sales(12, 1.5, 6) + sales(15, 1.5, 4))
    assert ab.ratio_for(ratios, 4) == pytest.approx(1.2)
    assert ab.ratio_for(ratios, 5) == ratios["4+"]  # 9 sales: not enough, so the wider group
    assert ab.ratio_for(ratios, 11) == pytest.approx(1.5)  # 10 or more are one group
    assert ab.ratio_for(ratios, 2) is None


def test_notify_sends_one_message_and_keeps_the_token_out_of_the_log(monkeypatch, caplog):
    sent = []
    monkeypatch.setattr(ab.config, "TELEGRAM_BOT_TOKEN", "TOKEN123")
    monkeypatch.setattr(ab.config, "TELEGRAM_CHAT_ID", "42")
    monkeypatch.setattr(ab.requests, "post", lambda url, **kw: sent.append((url, kw)) or MagicMock(ok=True))
    ab.notify_bids([])
    assert sent == []
    ab.notify_bids(["A 1,000", "B 2,000"])
    assert len(sent) == 1
    assert sent[0][1]["data"] == {"chat_id": "42", "text": "Auto-bid:\nA 1,000\nB 2,000"}
    assert sent[0][1]["timeout"] == 10

    def boom(url, **kw):
        raise ab.requests.ConnectionError(f"cannot reach {url}")

    monkeypatch.setattr(ab.requests, "post", boom)
    ab.notify_bids(["A 1,000"])  # must not raise
    assert "ConnectionError" in caplog.text and "TOKEN123" not in caplog.text


@pytest.mark.parametrize("live, expected", [("true", 1), ("false", 0)])
def test_main_reports_and_saves_only_the_bids_it_placed(monkeypatch, live, expected):
    told, saved = [], []
    deadline = datetime(2099, 1, 1, 19, 41, tzinfo=timezone.utc)
    monkeypatch.setenv("AUTO_BID_LIVE", live)
    monkeypatch.setattr(ab.config, "validate", lambda: None)
    monkeypatch.setattr(ab, "candidates", lambda now: [{"id": "1", "name": "Giannini", "dl": deadline, "room": 2e6}])
    monkeypatch.setattr(ab, "load_sale_ratios", lambda: {})
    page = MagicMock(url="https://www.pmanager.org/comprar_jog_lista.asp?jg_id=1")
    page.inner_text.return_value = "ok"
    monkeypatch.setattr(ab, "BaseScraper", lambda **kw: MagicMock(page=page))
    monkeypatch.setattr(ab.time, "sleep", lambda s: None)
    monkeypatch.setattr(ab, "load_negotiation", lambda p, url, name: ("", None))
    monkeypatch.setattr(ab, "read_stat", lambda soup, label: {"Estimated Transfer Value": "11,343,550", "Bids": "6", "Bids Average (Scout)": "900,400"}.get(label))
    monkeypatch.setattr(ab, "decide", lambda **kw: (2_085_000, "bid 2,085,000"))
    monkeypatch.setattr(ab, "recent_sales", lambda text, today: [1] * ab.MIN_SALES_365)
    monkeypatch.setattr(ab, "place_bid", lambda p, bid: None)
    monkeypatch.setattr(ab, "notify_bids", told.extend)
    monkeypatch.setattr(ab, "save_bid_snapshots", saved.extend)
    ab.main()
    assert told == ["Giannini 2,085,000 (6 บิด เฉลี่ย 900,400) หมดเวลา 02:41"][:expected]
    assert len(saved) == expected
    for record in saved:
        assert (record["player_id"], record["deadline"]) == ("1", deadline.isoformat())
        assert (record["estimated_value"], record["bids_count"], record["bids_avg"]) == (11_343_550, 6, 900_400)


def test_save_bid_snapshots_upserts_each_row_and_never_raises(monkeypatch, caplog):
    db = MagicMock()
    upsert = db.return_value.client.table.return_value.upsert
    monkeypatch.setattr(ab, "SupabaseManager", db)
    ab.save_bid_snapshots([])
    assert not db.called
    upsert.return_value.execute.side_effect = [RuntimeError("down"), None]
    ab.save_bid_snapshots([{"player_id": "1", "name": "A"}, {"player_id": "2", "name": "B"}])
    db.return_value.client.table.assert_called_with("listing_history")
    assert [c.args[0]["player_id"] for c in upsert.call_args_list] == ["1", "2"]
    assert upsert.call_args.kwargs == {"on_conflict": "player_id,deadline"}
    assert "A: bid figures not saved" in caplog.text


def picked(monkeypatch, now, deadlines):
    base = {"age": 25, "potential": "Good", "estimated_value": 20_000_000, "asking_price": 0}
    fake_listings(monkeypatch, [{**base, "name": d, "deadline": f"2026-12-09 {d}:00"} for d in deadlines])
    return [r["name"] for r in ab.candidates(datetime.fromisoformat(f"2026-12-09 {now}+00:00"))]


def test_each_run_takes_its_own_quarter_hour_of_deadlines(monkeypatch):
    # bids go in 5 min before the end; a run may start up to 5 min late: the 12:00 run owns (12:10, 12:25]
    deadlines = ["12:10", "12:11", "12:25", "12:26", "12:40", "12:41"]
    assert picked(monkeypatch, "12:00:40", deadlines) == ["12:11", "12:25"]
    assert picked(monkeypatch, "12:04:37", deadlines) == ["12:11", "12:25"]  # late start, same listings
    assert picked(monkeypatch, "12:15:40", deadlines) == ["12:26", "12:40"]  # no overlap, no gap


def test_manual_test_run_looks_ahead_from_now(monkeypatch):
    monkeypatch.setattr(ab, "TEST_MINUTES", 60)
    assert picked(monkeypatch, "12:00:00", ["12:05", "13:00", "13:01"]) == ["12:05", "13:00"]


def test_candidates_are_in_deadline_order(monkeypatch):
    assert picked(monkeypatch, "12:00:00", ["12:20", "12:12"]) == ["12:12", "12:20"]


def test_seconds_until_bid_is_five_minutes_before_the_deadline(monkeypatch):
    dl = datetime(2026, 12, 9, 12, 20, tzinfo=timezone.utc)
    assert ab.seconds_until_bid(dl, datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)) == 15 * 60
    assert ab.seconds_until_bid(dl, datetime(2026, 12, 9, 12, 17, tzinfo=timezone.utc)) == 0
    monkeypatch.setattr(ab, "TEST_MINUTES", 60)  # a manual test run never waits
    assert ab.seconds_until_bid(dl, datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)) == 0


def test_main_waits_and_logs_in_again_before_bidding(monkeypatch):
    waits, scraper = [], MagicMock()
    scraper.page.url = "https://www.pmanager.org/comprar_jog_lista.asp?jg_id=1"
    scraper.login.side_effect = lambda *a: waits.append("login")
    monkeypatch.setattr(ab.config, "validate", lambda: None)
    monkeypatch.setattr(ab, "candidates", lambda now: [
        {"id": "1", "name": "A", "dl": datetime(2099, 1, 1, tzinfo=timezone.utc), "room": 2e6}])
    monkeypatch.setattr(ab, "load_sale_ratios", lambda: {})
    monkeypatch.setattr(ab, "BaseScraper", lambda **kw: scraper)
    monkeypatch.setattr(ab, "seconds_until_bid", lambda dl, now: 600)
    monkeypatch.setattr(ab.time, "sleep", lambda s: waits.append(s))
    monkeypatch.setattr(ab, "load_negotiation", lambda p, url, name: waits.append("read"))
    ab.main()
    assert waits == ["login", ab.PAGE_DELAY, 600, "login", "read"] or waits == ["login", 600, "login", ab.PAGE_DELAY, "read"]
