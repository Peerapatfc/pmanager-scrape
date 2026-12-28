from unittest.mock import MagicMock

from src.scrapers.transfer import TransferScraper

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


def history_price(html):
    scraper = TransferScraper(base_url="https://example.test")
    scraper.page = MagicMock()
    scraper.page.content.return_value = html
    return scraper.get_player_history("1")


def test_reads_the_latest_price():
    assert history_price(TRANSFERS) == 57_972_200


def test_never_transferred_is_zero_not_a_later_sections_price():
    assert history_price(NEVER) == 0.0
