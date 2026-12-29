"""Tests for main_listing_history.py."""

from datetime import date, datetime, timezone

from bs4 import BeautifulSoup

import main_listing_history as lh

NOW = datetime(2026, 12, 27, 10, 30, tzinfo=timezone.utc)  # December: game clock = UTC
DL = datetime(2026, 12, 27, 10, 58, tzinfo=timezone.utc)
ROW = {"id": "1", "name": "A", "position": "ML", "age": 27, "quality": "Formidable", "potential": "Terrible"}


def stats(**pairs):
    return BeautifulSoup("".join(f"<span>{k}</span><b>{v}</b>" for k, v in pairs.items()), "html.parser")


def test_due_snapshots_keeps_only_listings_ending_within_30_minutes():
    rows = [{"id": "in", "deadline": "2026-12-27 10:58:00"}, {"id": "late", "deadline": "2026-12-27 11:01:00"},
            {"id": "past", "deadline": "2026-12-27 10:29:00"}, {"id": "bad", "deadline": "N/A"}]
    assert [r["id"] for r in lh.due_snapshots(rows, NOW)] == ["in"]


def test_due_snapshots_caps_the_run_at_the_most_valuable():
    rows = [{"id": str(i), "deadline": "2026-12-27 10:58:00", "estimated_value": i} for i in range(200)]
    ids = [r["id"] for r in lh.due_snapshots(rows, NOW)]
    assert sorted(ids, key=int) == [str(i) for i in range(50, 200)]


def test_due_snapshots_reads_the_picked_listings_in_deadline_order():
    rows = [{"id": "rich", "deadline": "2026-12-27 10:55:00", "estimated_value": 30},
            {"id": "soon", "deadline": "2026-12-27 10:32:00", "estimated_value": 10},
            {"id": "mid", "deadline": "2026-12-27 10:45:00", "estimated_value": 20}]
    assert [r["id"] for r in lh.due_snapshots(rows, NOW)] == ["soon", "mid", "rich"]


def test_snapshot_keeps_a_zero_asking_price():
    soup = stats(**{"Estimated Transfer Value": "20.000.000 baht", "Asking Price for Bid": "0 baht",
                    "Bids": "3", "Bids Average (Scout)": "1.669.650 baht"})
    rec = lh.snapshot_record({**ROW, "dl": DL}, soup, NOW)
    assert (rec["asking_price"], rec["estimated_value"], rec["bids_count"], rec["bids_avg"]) == (0, 20_000_000, 3, 1_669_650)
    assert rec["player_id"] == "1" and rec["deadline"] == DL.isoformat()
    assert not {"status", "sale_price", "sale_date"} & rec.keys()


def test_snapshot_without_figures_is_none():
    assert lh.snapshot_record({**ROW, "dl": DL}, stats(), NOW) is None


HISTORY = ('<div id="tabela_titulo">Transfers</div><table class="table_border">'
           '<tr><td>Date</td><td>Of</td><td>To</td><td>Value</td></tr>'
           '<tr class="list1"><td>08/11/2026</td><td>A</td><td><a href=ver_equipa.asp?equipa=31245>B.L.D. Vanspor</a></td><td>3.118.000 baht</td></tr>'
           '<tr class="list2"><td>27/03/2026</td><td>C</td><td>A</td><td>15.450.000 baht</td></tr></table>')


def test_parse_transfers():
    assert lh.parse_transfers(HISTORY) == [
        (date(2026, 11, 8), 3_118_000, "B.L.D. Vanspor", "31245"), (date(2026, 3, 27), 15_450_000, "A", None)]
    assert lh.parse_transfers("<html>error</html>") is None


# what page.content() returns: the browser keeps the first of the site's two class attributes and adds tbody
REAL = ('<div id="tabela_titulo">Transfers&nbsp; </div><br><table class="table_border" width="75%"><tbody>'
        '<tr class="table_header"><td>Date</td><td>Of</td><td>To</td><td>Value</td></tr>'
        '<tr class="list1"><td><div>27/12/2026</div></td>'
        '<td><div><a href="ver_equipa.asp?equipa=29450">A Cascata/Uzhhorod </a></div></td>'
        '<td><div><a href="ver_equipa.asp?equipa=31245">B.L.D. Vanspor</a></div></td>'
        '<td><div>57.972.200 baht</div></td></tr></tbody></table>')


def test_parse_transfers_reads_the_table_as_the_browser_returns_it():
    assert lh.parse_transfers(REAL) == [(date(2026, 12, 27), 57_972_200, "B.L.D. Vanspor", "31245")]


def test_a_player_never_transferred_has_an_empty_history():
    # the real page: no table, a message instead; a table further down belongs to another section
    html = ('<div id="tabela_titulo">Transfers&nbsp; </div><br><center>There are no records yet.</center>'
            + HISTORY.split("</div>", 1)[1])
    assert lh.parse_transfers(html) == []


def test_sale_on_deadline_day_is_sold():
    d = date(2026, 12, 27)
    assert lh.match_sale([(d, 5, "B", "2")], DL, date(2026, 12, 28)) == {
        "status": "sold", "sale_price": 5, "sale_date": d.isoformat(), "buyer_team": "B", "buyer_team_id": "2"}


def test_off_a_ten_minute_mark_only_the_day_of_the_next_mark_counts():
    today = date(2026, 12, 28)
    mid_day = DL.replace(hour=10, minute=35)  # moves at 10:40 the same day
    assert lh.match_sale([(date(2026, 12, 28), 5, "B", "2")], mid_day, today) is None  # a later listing's sale
    late = DL.replace(hour=23, minute=55)  # moves at 00:00 the next day
    assert lh.match_sale([(date(2026, 12, 27), 5, "B", "2")], late, today) is None  # an earlier listing's sale
    assert lh.match_sale([(date(2026, 12, 28), 5, "B", "2")], late, today)["sale_price"] == 5


def test_on_a_ten_minute_mark_both_days_count():
    for d in (date(2026, 12, 27), date(2026, 12, 28)):
        assert lh.match_sale([(d, 5, "B", "2")], DL.replace(hour=23, minute=50), date(2026, 12, 28))["status"] == "sold"


def test_an_older_transfer_is_not_this_sale():
    old = [(date(2026, 11, 8), 3_118_000, "B", "2")]
    assert lh.match_sale(old, DL, date(2026, 12, 28)) is None          # can still show up
    assert lh.match_sale(old, DL, date(2026, 12, 30)) == {"status": "unsold"}


def test_unreadable_history_stays_open():
    assert lh.match_sale(None, DL, date(2027, 1, 30)) is None


def test_the_deadline_day_transfer_beats_a_resale_the_next_day():
    transfers = [(date(2026, 12, 28), 999, "C", "3"), (date(2026, 12, 27), 5, "B", "2")]  # newest first, as on the page
    assert lh.match_sale(transfers, DL, date(2026, 12, 28))["sale_price"] == 5


def test_rows_that_cannot_be_parsed_are_not_an_empty_history():
    assert lh.parse_transfers(HISTORY.replace("/", "-")) is None


FIGURES = "<span>Estimated Transfer Value</span><b>20.000.000 baht</b>"
SALE = ('<div id="tabela_titulo">Transfers</div><table class="table_border">'
        '<tr class="list1"><td>20/12/2026</td><td>A</td><td><a href=ver_equipa.asp?equipa=31245>B</a></td><td>3.118.000 baht</td></tr></table>')
OPEN_SALE = {"player_id": "9", "name": "Z", "deadline": "2026-12-20T10:00:00+00:00"}


ALREADY_BID = "https://www.pmanager.org/alterar_jog.asp?id_transacao=1&tipo=0"


class FakePage:
    """Playwright page stand-in: ``goto`` serves the HTML for the player id in the URL, or raises it."""

    def __init__(self, pages):
        self.pages, self.url, self.html = pages, "", ""

    def goto(self, url):
        self.url = url
        self.html = self.pages[url.rsplit("=", 1)[1]]
        if self.html == ALREADY_BID:
            self.url = ALREADY_BID
        if isinstance(self.html, Exception):
            raise self.html

    def wait_for_load_state(self, state):
        pass

    def wait_for_selector(self, selector, timeout=None):
        pass

    def inner_text(self, selector):
        return self.html

    def content(self):
        return self.html

    def title(self):
        return "PManager"


class FakeTable:
    """Supabase table stand-in that records the writes."""

    def __init__(self):
        self.upserts, self.updates, self.ignored_duplicates = [], [], []

    def upsert(self, record, on_conflict, ignore_duplicates=False):
        self.ignored_duplicates.append(ignore_duplicates)
        self.upserts.append((record, on_conflict))
        return self

    def update(self, values):
        self.updates.append((values, {}))
        return self

    def eq(self, column, value):
        self.updates[-1][1][column] = value
        return self

    def execute(self):
        return self


STILL_OPEN = datetime(2099, 1, 1, tzinfo=timezone.utc)  # process() compares the deadline with the real clock


def snapshot(pid, dl=STILL_OPEN):
    return {**ROW, "id": pid, "dl": dl}


def test_one_failing_player_does_not_stop_the_rest(monkeypatch):
    monkeypatch.setattr(lh.time, "sleep", lambda s: None)
    table = FakeTable()
    page = FakePage({"1": RuntimeError("boom"), "2": FIGURES})
    assert lh.process(page, [snapshot("1"), snapshot("2")], [], table, False) == (1, 0)
    assert [(r["player_id"], c) for r, c in table.upserts] == [("2", "player_id,deadline")]


def test_a_page_without_figures_writes_nothing(monkeypatch):
    monkeypatch.setattr(lh.time, "sleep", lambda s: None)
    table = FakeTable()
    assert lh.process(FakePage({"1": "<html>error</html>"}), [snapshot("1")], [], table, False) == (0, 0)
    assert table.upserts == [] and table.updates == []


def test_a_listing_that_closed_while_queued_is_not_opened(monkeypatch):
    monkeypatch.setattr(lh.time, "sleep", lambda s: None)
    table = FakeTable()
    page = FakePage({"1": FIGURES, "2": FIGURES})
    opened, goto = [], page.goto
    page.goto = lambda url: (opened.append(url.rsplit("=", 1)[1]), goto(url))
    closed = snapshot("1", datetime(2020, 1, 1, tzinfo=timezone.utc))
    assert lh.process(page, [closed, snapshot("2")], [], table, False) == (1, 0)
    assert opened == ["2"] and [r["player_id"] for r, _ in table.upserts] == ["2"]


def test_a_sale_updates_only_its_own_listing(monkeypatch):
    monkeypatch.setattr(lh.time, "sleep", lambda s: None)
    table = FakeTable()
    assert lh.process(FakePage({"9": SALE}), [], [OPEN_SALE], table, False) == (0, 1)
    [(values, where)] = table.updates
    assert values.pop("checked_at")
    assert values == {"status": "sold", "sale_price": 3_118_000, "sale_date": "2026-12-20",
                      "buyer_team": "B", "buyer_team_id": "31245"}
    assert where == {"player_id": "9", "deadline": OPEN_SALE["deadline"]}


def test_dry_run_writes_nothing(monkeypatch):
    monkeypatch.setattr(lh.time, "sleep", lambda s: None)
    table = FakeTable()
    page = FakePage({"1": FIGURES, "9": SALE})
    assert lh.process(page, [snapshot("1")], [OPEN_SALE], table, True) == (1, 1)
    assert table.upserts == [] and table.updates == []


class FakeQuery:
    """``select().order().range()`` over a list, capped per request like PostgREST."""

    def __init__(self, rows):
        self.rows, self.window = rows, (0, 999)

    def select(self, columns):
        return self

    def order(self, column):
        return self

    def range(self, start, end):
        self.window = (start, end)
        return self

    def execute(self):
        start, end = self.window
        self.data = self.rows[start:min(end + 1, start + 1000)]
        return self


def test_fetch_listings_reads_past_the_1000_row_limit():
    rows = [{"id": str(i)} for i in range(2001)]

    class Client:
        def table(self, name):
            return FakeQuery(rows)

    assert lh.fetch_listings(Client()) == rows


def test_a_lookup_without_a_result_is_still_marked_checked(monkeypatch):
    monkeypatch.setattr(lh.time, "sleep", lambda s: None)
    for page_html in ("<html>error</html>", RuntimeError("boom")):
        table = FakeTable()
        assert lh.process(FakePage({"9": page_html}), [], [OPEN_SALE], table, False) == (0, 0)
        [(values, where)] = table.updates
        assert list(values) == ["checked_at"] and where["player_id"] == "9"


class RecordingQuery:
    """Records the filters put on a ``listing_history`` select."""

    def __init__(self):
        self.calls, self.data = [], []

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            return self

        return call

    def execute(self):
        return self


def test_pending_sales_takes_the_longest_unchecked_first():
    query = RecordingQuery()

    class Client:
        def table(self, name):
            return query

    assert lh.pending_sales(Client(), NOW) == []
    calls = {name: (args, kwargs) for name, args, kwargs in query.calls if name != "order"}
    assert calls["lt"][0] == ("deadline", "2026-12-27T08:30:00Z")   # grace period
    assert calls["gt"][0] == ("deadline", "2026-12-13T10:30:00Z")   # stop retrying after 14 days
    assert calls["or_"][0] == ('checked_at.is.null,checked_at.lt."2026-12-26T22:30:00Z"',)
    assert [(args, kwargs) for name, args, kwargs in query.calls if name == "order"] == [
        (("checked_at",), {"nullsfirst": True}), (("deadline",), {})]


def test_a_player_we_bid_on_is_saved_from_the_market_row(monkeypatch):
    monkeypatch.setattr(lh.time, "sleep", lambda s: None)
    table = FakeTable()
    row = {**snapshot("1"), "estimated_value": 20_000_000, "asking_price": 0}
    assert lh.process(FakePage({"1": ALREADY_BID}), [row], [], table, False) == (1, 0)
    [(record, _)] = table.upserts
    assert (record["player_id"], record["estimated_value"], record["asking_price"]) == ("1", 20_000_000, 0)
    assert not {"bids_count", "bids_avg", "status"} & record.keys()
    assert table.ignored_duplicates == [True]  # an earlier snapshot of the same listing wins
