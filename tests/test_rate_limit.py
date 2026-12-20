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
    s.base_interval = s.min_interval = 0  # no spacing here; the spacing tests set their own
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


def test_retry_after_only_lengthens_the_wait_and_is_capped(sleeps):
    s = _scraper([
        _resp(429, headers={"Retry-After": "1"}),     # shorter than our step: step wins
        _resp(429, headers={"Retry-After": "9999"}),  # huge: capped
        _resp(200),
    ])
    s._fetch_html("u")
    assert sleeps == [5.0, transfer.RATE_LIMIT_MAX_WAIT]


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


def test_spacing_doubles_on_429_and_recovers(sleeps):
    s = _scraper([_resp(429), _resp(429), _resp(200)] + [_resp(200)] * 40)
    s.base_interval = s.min_interval = 0.5
    s._fetch_html("u")
    assert s.min_interval == 2.0  # 0.5 -> 1 -> 2
    for _ in range(transfer.CLEAN_STREAK_TO_SPEED_UP):
        s._fetch_html("u")
    assert s.min_interval == 1.0  # halved after a clean streak
    for _ in range(transfer.CLEAN_STREAK_TO_SPEED_UP):
        s._fetch_html("u")
    assert s.min_interval == 0.5  # never below the base


def test_spacing_is_capped(sleeps):
    s = _scraper([_resp(429)] * 4)
    s.base_interval = s.min_interval = 6.0
    try:
        s._fetch_html("u")
    except RateLimitError:
        pass
    assert s.min_interval == transfer.MAX_REQUEST_INTERVAL


def test_is_blocked_needs_a_full_window_of_mostly_429(sleeps):
    s = _scraper([])
    for _ in range(transfer.RATE_WINDOW - 1):
        s._note_response(True)
    assert not s.is_blocked()  # window not full yet
    s._note_response(True)
    assert s.is_blocked()
    for _ in range(transfer.RATE_WINDOW):
        s._note_response(False)
    assert not s.is_blocked()
