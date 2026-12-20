"""Quality > Good OR potential > Passable filter for the all-transfer scrape."""

from src.scrapers.transfer import TransferScraper, meets_scrape_criteria


def test_quality_above_good():
    assert meets_scrape_criteria("Very Good", "Low")
    assert not meets_scrape_criteria("Good", "Low")


def test_potential_above_passable():
    assert meets_scrape_criteria("Bad", "Good")
    assert not meets_scrape_criteria("Bad", "Passable")


def test_either_is_enough_and_unknown_fails():
    assert meets_scrape_criteria("Excellent", None)
    assert meets_scrape_criteria(None, "World Class")
    assert not meets_scrape_criteria(None, None)
    assert not meets_scrape_criteria("??", "??")


def test_search_urls():
    q_url, p_url = TransferScraper.criteria_search_urls()
    assert "&qual_op=%3E&qual=6&" in q_url and "&prog=Any&" in q_url
    assert "&prog_op=%3E&prog=5&" in p_url and "&qual=Any&" in p_url
