"""The transfer market run: what it saves to players and which listings it keeps."""

from datetime import timedelta
from unittest.mock import MagicMock

import main_all_transfer
from src.core.utils import game_now
from src.services.supabase_client import SupabaseManager


class FakeTable:
    """In-memory stand-in for the Supabase queries sync_transfer_listings makes."""

    def __init__(self, rows, fail_upsert=False):
        self.rows = {r["id"]: r for r in rows}
        self.fail_upsert = fail_upsert

    def table(self, name):
        assert name == "transfer_listings"
        self.action, self.match, self.span = "select", lambda r: True, None
        return self

    def upsert(self, batch):
        self.action, self.batch = "upsert", batch
        return self

    def select(self, _cols):
        return self

    def order(self, _col):
        return self

    def range(self, first, last):
        self.span = slice(first, last + 1)
        return self

    def delete(self):
        self.action = "delete"
        return self

    def lt(self, col, value):
        self.match = lambda r: r[col] is not None and r[col] < value
        return self

    def in_(self, col, values):
        self.match = lambda r: r[col] in values
        return self

    def execute(self):
        if self.action == "upsert":
            if self.fail_upsert:
                raise RuntimeError("db down")
            self.rows.update({r["id"]: r for r in self.batch})
        elif self.action == "delete":
            self.rows = {k: r for k, r in self.rows.items() if not self.match(r)}
        return MagicMock(data=sorted(self.rows.values(), key=lambda r: r["id"])[self.span or slice(None)])


def manager(table):
    db = SupabaseManager.__new__(SupabaseManager)
    db.client = table
    return db


def at(hours):
    return (game_now() + timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M:%S")


def listing(pid, hours=5, price=1):
    return {"id": pid, "deadline": None if hours is None else at(hours), "asking_price": price}


def details(pid, tier="World Class"):
    return {
        "id": pid, "name": "A", "age": "20", "Quality": tier, "Potential": tier,
        "estimated_value": 100, "asking_price": 50, "deadline": "Tomorrow at 23:59",
        "bids_count": "3", "bids_avg": "60", "Passing": 12,
    }


def run_main(monkeypatch, tmp_path, db, pages):
    """Run main() with ``pages`` as id -> details, or an exception for a page that fails."""
    scraper = MagicMock()
    scraper.criteria_search_urls.return_value = ["url"]
    scraper.search_transfer_list.return_value = list(pages)
    scraper.is_blocked.return_value = False
    scraper.listed = {}
    db.get_stored_profiles = MagicMock(return_value={})
    scraper.get_player_details.side_effect = lambda pid, _stored: (
        (_ for _ in ()).throw(pages[pid]) if isinstance(pages[pid], Exception) else pages[pid]
    )
    monkeypatch.setattr(main_all_transfer, "TransferScraper", lambda **_: scraper)
    monkeypatch.setattr(main_all_transfer, "SupabaseManager", lambda: db)
    monkeypatch.setattr(main_all_transfer, "config", MagicMock())
    monkeypatch.chdir(tmp_path)  # the CSV backup goes to the working directory
    main_all_transfer.main()


def test_bids_count_reaches_players_table(monkeypatch, tmp_path):
    db = manager(None)
    db.sync_transfer_listings = MagicMock()
    db._upsert_batched = MagicMock()
    run_main(monkeypatch, tmp_path, db, {"1": details("1")})

    table, rows = db._upsert_batched.call_args[0]
    assert table == "players"
    assert (rows[0]["bids_count"], rows[0]["bids_avg"]) == ("3", "60")
    assert rows[0]["skills"] == {"Passing": 12}


def test_run_keeps_failed_pages_and_drops_ended_gone_and_rejected(monkeypatch, tmp_path):
    table = FakeTable([
        listing("1"), listing("2"), listing("3"), listing("4"), listing("5", hours=-1), listing("6", hours=None),
    ])
    db = manager(table)
    db.upsert_players = MagicMock()
    run_main(monkeypatch, tmp_path, db, {
        "1": details("1"),              # read again: updated
        "2": RuntimeError("timeout"),   # still listed, page failed: old row kept
        "3": details("3", "Weak"),      # no longer meets the criteria: deleted
        "5": RuntimeError("timeout"),   # page failed, but its deadline has passed: deleted
        "7": details("7"),              # new listing
    })                                  # 4 and 6 (no deadline) left the market: deleted

    assert set(table.rows) == {"1", "2", "7"}
    assert (table.rows["1"]["asking_price"], table.rows["2"]["asking_price"]) == (50, 1)


def test_failed_upsert_does_not_empty_the_table():
    table = FakeTable([listing("1")], fail_upsert=True)
    manager(table).sync_transfer_listings([listing("1", price=9)], {"1"})
    assert table.rows["1"]["asking_price"] == 1


def test_no_records_deletes_nothing():
    table = FakeTable([listing("1"), listing("2", hours=-1)])
    manager(table).sync_transfer_listings([], set())
    assert set(table.rows) == {"1", "2"}


def test_cleanup_reads_past_the_first_1000_rows():
    ids = [f"{i:05}" for i in range(2300)]
    table = FakeTable([listing(i) for i in ids])
    manager(table).sync_transfer_listings([listing(ids[0])], set(ids[:1200]))
    assert set(table.rows) == set(ids[:1200])
