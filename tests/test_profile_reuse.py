"""Profile pages are skipped for players whose age and skills have not changed."""

from unittest.mock import MagicMock

import pytest
from bs4 import BeautifulSoup

from src.scrapers.transfer import TransferScraper, parse_listed_players

SKILLS = {
    "Handling": 3, "Out of Area": 0, "Reflexes": 1, "Agility": 1, "Tackling": 20, "Heading": 20,
    "Passing": 20, "Positioning": 7, "Finishing": 5, "Technique": 6, "Speed": 7, "Strength": 4,
}

# Markup of a procurar.asp row as the server sends it (2026-12-31), shortened.
ROW = (
    "<table><tr class='sq-row'><td class='sq-c-name'><a href=ver_jogador.asp?jog_id=1 title=\"A\">A</a>"
    "<div class='sq-sks'>"
    + "".join(
        f"<span class='sq-sks__i is-o' title='{k}'><i>X</i><span class='sq-sk sq-sk--1'>{v}</span></span>"
        for k, v in SKILLS.items()
    )
    + "</div></td><td class='inf-tbl__c sq-x tlf-c-age'>23</td><td class='sq-qp'><span class='tlf-qpd'><span class='sq-mini'>"
    "<span class='inf-grade pm-qv' title=\"Excellent\"><span><span class='sq-gw'>Excellent</span> <b class='sq-gn'>78</b></span></span>"
    "<span class='inf-grade pm-av' title=\"Excellent\"><span><span class='sq-gw'>Excellent</span> <b class='sq-gn'>79</b></span></span>"
    "<span class='inf-grade' title=\"Bad\"><span><span class='sq-gw'>Bad</span></span></span></span></span></td>"
    "<td><a class='tlf-ico' href='comprar_jog_lista.asp?jg_id=1'>1</a></td></tr></table>"
)

STORED = {
    "id": "1", "name": "A", "position": "D L", "age": 23, "nationality": "Egypt", "skill_flags": {"Heading": "max"},
    # The database returns some skills as floats.
    "skills": {**{k: float(v) for k, v in SKILLS.items()}, "Fitness": "Fit", "asking_price": 1},
}


def fetch(stored, row=ROW):
    """Search one page, read player 1, and return his details and the pages opened."""
    opened = []

    def page(url, selector="body"):
        opened.append(url.split("/")[-1].split(".asp")[0])
        return row if "procurar" in url else "<html></html>"

    scraper = TransferScraper(base_url="https://x")
    scraper._fetch_html = page
    assert scraper.search_transfer_list("https://x/procurar.asp") == ["1"]
    return scraper.get_player_details("1", stored), opened[1:]


def test_search_row_is_parsed():
    assert parse_listed_players(BeautifulSoup(ROW, "html.parser")) == {
        "1": {"age": "23", **SKILLS, "Quality": "Excellent", "quality_score": 78, "Affected Quality": "Excellent 79", "Potential": "Bad"}
    }


def test_unchanged_player_skips_the_profile_page():
    details, opened = fetch(STORED)
    assert opened == ["comprar_jog_lista"]
    assert details == {
        "id": "1", "url": "https://x/ver_jogador.asp?jog_id=1", "name": "A", "position": "D L", "nationality": "Egypt",
        "age": "23", "skill_flags": {"Heading": "max"}, **SKILLS, "Fitness": "Fit",
        "Quality": "Excellent", "quality_score": 78, "Affected Quality": "Excellent 79", "Potential": "Bad",
        "estimated_value": 0, "asking_price": 0, "deadline": "N/A", "bids_count": "0", "bids_avg": "0",
    }


@pytest.mark.parametrize("stored", [
    None,                                                       # not in the database
    {**STORED, "age": 22},                                      # a year older
    {**STORED, "skills": {**STORED["skills"], "Passing": 19}},  # a skill changed at the same age
    {**STORED, "skill_flags": None},                            # never read from a profile page
])
def test_changed_or_unknown_player_opens_the_profile_page(stored):
    assert fetch(stored)[1] == ["comprar_jog_lista", "ver_jogador"]


def test_search_row_without_quality_opens_the_profile_page():
    assert fetch(STORED, ROW.replace("pm-qv", "other"))[1] == ["comprar_jog_lista", "ver_jogador"]


@pytest.mark.parametrize("label", ["Average of the other clubs' bids (Scout)", "Bids Average (Scout)"])
def test_average_bid_is_read_under_either_label(label):
    price_page = (
        f'<div class="cj-stat"><span>Bids</span><b>2</b></div><div class="cj-stat"><span>{label}</span><b>34.982.100 baht</b></div>'
    )
    scraper = TransferScraper(base_url="https://x")
    scraper._fetch_html = lambda url, selector="body": price_page if "comprar" in url else "<html></html>"
    scraper.page = MagicMock()
    scraper.page.content.return_value = price_page

    assert scraper.get_player_details("1")["bids_avg"] == "34.982.100 baht"
    assert scraper.get_bid_info("1")["bids_avg"] == "34.982.100 baht"
