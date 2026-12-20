"""TeamInfoScraper parsing of the redesigned /info.asp page (inf-* classes)."""

from bs4 import BeautifulSoup

from src.scrapers.team import TeamInfoScraper

HTML = """
<section class="inf-hero"><h1 class="inf-hero__name">1stQueue</h1>
  <div class="inf-cell"><div class="inf-cell__k">MANAGER</div><div class="inf-cell__v">Magneto888 <a>x</a></div></div>
</section>
<div class="inf-money"><div class="inf-eyebrow">Available Funds</div>
  <div class="inf-money__v">263.433.900 baht</div><span class="inf-chip">Excellent</span></div>
<div class="inf-fact"><span class="inf-fact__k">Players</span><span class="inf-fact__v">18</span></div>
<div class="inf-fact"><span class="inf-fact__k">Wages Sum</span>
  <span class="inf-fact__v">6.301.600 baht (+ 2.031.900 baht)</span></div>
<div class="inf-fact"><span class="inf-fact__k">Academy</span>
  <span class="inf-fact__v"><span class="inf-grade">World Class</span></span></div>
"""


def test_redesigned_values():
    v = TeamInfoScraper._redesigned_values(BeautifulSoup(HTML, "html.parser"))
    assert v["name"] == "1stQueue"
    assert v["manager"] == "Magneto888 x"
    assert v["available funds"] == "263.433.900 baht"
    assert v["players"] == "18"
    assert v["wages sum"] == "6.301.600 baht (+ 2.031.900 baht)"
    assert v["academy"] == "World Class"
