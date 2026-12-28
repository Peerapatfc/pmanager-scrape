from datetime import date, timedelta
from unittest.mock import MagicMock

import update_final_prices as ufp
from src.core.utils import game_now
from src.scrapers.transfer import TransferScraper
from src.services.supabase_client import SupabaseManager

# what page.content() returns: the browser keeps the first of the site's two class attributes
TRANSFERS = (
    '<div id="tabela_titulo">Transfers&nbsp; </div><br>'
    '<table class="table_border" width="75%"><tbody>'
    '<tr class="table_header"><td>Date</td><td>Of</td><td>To</td><td>Value</td></tr>'
    '<tr class="list1"><td><div>27/12/2026</div></td>'
    '<td><div><a href="ver_equipa.asp?equipa=29450">A Cascata/Uzhhorod </a></div></td>'
    '<td><div><a href="ver_equipa.asp?equipa=31245">B.L.D. Vanspor</a></div></td>'
    '<td><div>57.972.200 baht</div></td></tr></tbody></table>'
)

# never transferred: a message instead of the table; the next section has a table of its own
NEVER = (
    '<div id="tabela_titulo">Transfers&nbsp; </div><br><center>There are no records yet.</center>'
    '<div id="tabela_titulo">Loans</div><br><table class="table_border">'
    "<tr class=list1><td>a</td><td>b</td><td>c</td><td>999</td></tr></table>"
)


SALE_DAY = date(2026, 12, 27)  # the date in TRANSFERS


def history_price(html, days=(SALE_DAY,)):
    scraper = TransferScraper(base_url="https://example.test")
    scraper.page = MagicMock()
    scraper.page.content.return_value = html
    return scraper.get_player_history("1", list(days))


def test_reads_the_price_of_a_transfer_on_one_of_the_days():
    assert history_price(TRANSFERS) == 57_972_200
    assert history_price(TRANSFERS, [date(2026, 12, 26), SALE_DAY]) == 57_972_200


def test_an_older_transfer_is_not_this_listings_sale():
    assert history_price(TRANSFERS, [date(2026, 12, 28)]) == 0.0


def test_never_transferred_is_zero_not_a_later_sections_price():
    assert history_price(NEVER) == 0.0


def run_updater(monkeypatch, deadline, bid_info=None):
    db, scraper = MagicMock(), MagicMock()
    rows = deadline if isinstance(deadline, list) else [{"id": "1", "deadline": deadline, "bids_avg": "0"}]
    db.get_players_for_price_update.return_value = rows
    scraper.get_player_history.return_value = 100.0
    scraper.get_bid_info.return_value = bid_info
    monkeypatch.setattr(ufp, "config", MagicMock())
    monkeypatch.setattr(ufp, "SupabaseManager", lambda: db)
    monkeypatch.setattr(ufp, "TransferScraper", lambda **_: scraper)
    ufp.main()
    return db, scraper


def test_updater_looks_for_a_sale_on_the_listings_own_day(monkeypatch):
    _, scraper = run_updater(monkeypatch, "2026-12-20 10:35:00")
    scraper.get_player_history.assert_called_once_with("1", [date(2026, 12, 20)])


def test_updater_skips_a_relative_deadline_whose_day_is_unknown(monkeypatch):
    past = game_now() - timedelta(hours=5)
    _, scraper = run_updater(monkeypatch, f"Today at {past:%H:%M}", bid_info={
        "estimated_value": 0, "bids_count": 0, "bids_avg": "0", "deadline": "N/A"})
    scraper.get_player_history.assert_not_called()


def test_updater_stores_a_refreshed_deadline_as_a_date(monkeypatch):
    soon = (game_now() + timedelta(days=1)).replace(second=0, microsecond=0)
    db, _ = run_updater(monkeypatch, f"{soon:%Y-%m-%d %H:%M:%S}", bid_info={
        "estimated_value": 0, "bids_count": 0, "bids_avg": "0", "deadline": f"Tomorrow at {soon:%H:%M}"})
    assert db.update_player.call_args[0][1]["deadline"] == f"{soon:%Y-%m-%d %H:%M:%S}"


NO_BIDS = {"estimated_value": 0, "bids_count": 0, "bids_avg": "0", "deadline": "N/A"}


def test_updater_saves_the_sale_price_of_a_closed_listing(monkeypatch):
    db, _ = run_updater(monkeypatch, "2026-12-20 10:35:00")
    assert db.update_player.call_args[0][1]["last_transfer_price"] == 100.0


def test_updater_caps_pages_and_refreshes_the_listings_ending_soonest(monkeypatch):
    monkeypatch.setattr(ufp.constants, "MAX_BID_REFRESHES", 2)
    monkeypatch.setattr(ufp.constants, "MAX_PRICE_LOOKUPS", 3)
    later = game_now() + timedelta(days=2)
    rows = [{"id": f"a{h}", "deadline": f"{later + timedelta(hours=h):%Y-%m-%d %H:%M:%S}"} for h in (3, 1, 2)]
    rows += [{"id": f"c{n}", "deadline": "2026-12-20 10:35:00"} for n in range(10)]
    _, scraper = run_updater(monkeypatch, rows, bid_info=NO_BIDS)
    assert [c[0][0] for c in scraper.get_bid_info.call_args_list] == ["a1", "a2"]
    assert scraper.get_player_history.call_count == 3


class FakeQuery:
    """A Supabase query that, like the server, returns at most 1000 rows per request."""

    def __init__(self, rows, filters):
        self.rows, self.filters, self.bounds = rows, filters, (0, 999)

    def __getattr__(self, name):
        def call(*args, **_):
            if name in ("gt", "gte", "lte"):
                self.filters.append(args[1])
            if name == "range":
                self.bounds = args
            return self

        return call

    def execute(self):
        start, end = self.bounds
        return MagicMock(data=self.rows[start : min(end, start + 999) + 1])


def test_players_for_price_update_reads_past_the_first_1000_rows():
    filters = []
    manager = SupabaseManager.__new__(SupabaseManager)
    manager.client = MagicMock()
    manager.client.table = lambda _: FakeQuery([{"id": str(i)} for i in range(2500)], filters)
    assert len(manager.get_players_for_price_update()) == 2500
    # deadlines are stored as "YYYY-MM-DD HH:MM:SS" text, so the bounds must compare as such
    assert filters and all("T" not in bound for bound in filters)


def test_updater_writes_only_columns_the_players_table_has(monkeypatch):
    # players has no estimated_value: PostgREST rejects the whole update, losing bids and deadline
    soon = (game_now() + timedelta(days=1)).replace(second=0, microsecond=0)
    db, _ = run_updater(monkeypatch, f"{soon:%Y-%m-%d %H:%M:%S}", bid_info={
        "estimated_value": 5_000_000, "bids_count": 2, "bids_avg": "10", "deadline": "N/A"})
    assert db.update_player.call_args[0][1] == {"bids_count": "2", "bids_avg": "10"}


def test_updater_writes_the_price_as_a_whole_number(monkeypatch):
    # last_transfer_price is bigint: PostgREST rejects "100.0"
    db, _ = run_updater(monkeypatch, "2026-12-20 10:35:00")
    assert type(db.update_player.call_args[0][1]["last_transfer_price"]) is int
