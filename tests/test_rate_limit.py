"""Tests for 429 backoff in TransferScraper._fetch_html."""

from unittest.mock import MagicMock

import pytest

from src.scrapers import transfer
from src.scrapers.transfer import RateLimitError, TransferScraper


def _resp(status: int, text: str = "<html>ok</html>", headers: dict | None = None) -> MagicMock:
    r = MagicMock()
    r.status_code = status
    r.text = text
    r.headers = headers or {}
    return r


def _scraper(responses: list) -> TransferScraper:
    s = TransferScraper(base_url="https://www.pmanager.org")
    s.min_interval = 0  # no spacing here; test_requests_are_spaced covers it
    s.http = MagicMock()
    s.http.get.side_effect = responses
    return s


@pytest.fixture
def sleeps(monkeypatch) -> list:
    calls: list = []
    monkeypatch.setattr(transfer.time, "sleep", calls.append)
    return calls


def test_retries_429_then_succeeds(sleeps):
    s = _scraper([_resp(429), _resp(429), _resp(200)])
    assert s._fetch_html("u") == "<html>ok</html>"
    assert sleeps == [5.0, 15.0]


def test_retry_after_header_wins_and_is_capped(sleeps):
    s = _scraper([_resp(429, headers={"Retry-After": "7"}), _resp(429, headers={"Retry-After": "9999"}), _resp(200)])
    s._fetch_html("u")
    assert sleeps == [7.0, transfer.RATE_LIMIT_MAX_WAIT]


def test_gives_up_with_rate_limit_error(sleeps):
    s = _scraper([_resp(429)] * 4)
    with pytest.raises(RateLimitError):
        s._fetch_html("u")
    assert len(sleeps) == 3
    assert s.http.get.call_count == 4


def test_other_errors_do_not_retry(sleeps):
    s = _scraper([_resp(500)])
    with pytest.raises(RuntimeError) as exc:
        s._fetch_html("u")
    assert not isinstance(exc.value, RateLimitError)
    assert sleeps == []


def test_requests_are_spaced(monkeypatch):
    now = [100.0]
    slept: list = []
    monkeypatch.setattr(transfer.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(transfer.time, "sleep", lambda s: (slept.append(s), now.__setitem__(0, now[0] + s)))
    s = _scraper([_resp(200)] * 3)
    s.min_interval = 0.5
    for _ in range(3):
        s._fetch_html("u")
    assert slept == [0.5, 0.5]  # first request goes straight out
