"""
Shared utility functions for pmanager-scrape.

Provides helpers for parsing game-specific data formats (currency strings,
auction deadlines) that are used across multiple scrapers and entry scripts.
"""

import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

# The game keeps Portuguese time: UTC+1 in summer, UTC+0 from the last Sunday of October (its clock read UTC on 2026-11-06).
# Deadlines, "Today" and "Tomorrow" are all on that clock, so they are never Bangkok time.
GAME_TZ = ZoneInfo("Europe/Lisbon")
_BKK_TZ = ZoneInfo("Asia/Bangkok")


def game_now() -> datetime:
    """Current time on the game's clock, as a naive datetime (the form deadlines are stored in)."""
    return datetime.now(tz=GAME_TZ).replace(tzinfo=None)


def game_to_bkk(game_time: datetime) -> datetime:
    """Convert a naive game-clock datetime to a naive Bangkok (UTC+7) datetime, for display."""
    return game_time.replace(tzinfo=GAME_TZ).astimezone(_BKK_TZ).replace(tzinfo=None)


def parse_deadline(deadline_str: str | None) -> datetime | None:
    """Parse a game deadline string into a naive datetime on the game's clock.

    The game displays deadlines as ``"Today at 10:19"`` or
    ``"Tomorrow at 08:00"``. This function converts them to an absolute
    naive ``datetime`` on the game's clock (Portuguese time, see ``GAME_TZ``).

    Args:
        deadline_str: Raw deadline text scraped from the game page, e.g.
            ``"Today at 14:30"`` or ``"Tomorrow at 08:00"``. Pass ``None``
            or an empty string to get ``None`` back.

    Returns:
        A naive :class:`~datetime.datetime` on the game's clock, or ``None`` if
        the string cannot be parsed.

    Examples:
        >>> parse_deadline("Today at 14:30")
        datetime(...)  # today's date (game clock) at 14:30
        >>> parse_deadline(None)
        None
    """
    if not deadline_str or not isinstance(deadline_str, str):
        return None

    txt = deadline_str.strip()
    time_match = re.search(r"(\d{1,2}):(\d{2})", txt)
    if not time_match:
        return None

    hour = int(time_match.group(1))
    minute = int(time_match.group(2))
    # "Today"/"Tomorrow" are dates on the game's clock, not the scraper's.
    now = game_now()

    lower = txt.lower()
    if "today" in lower:
        return now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    elif "tomorrow" in lower:
        return (now + timedelta(days=1)).replace(
            hour=hour, minute=minute, second=0, microsecond=0
        )

    # Handle "D/M/YY at HH:MM" or "D/M/YYYY at HH:MM"
    date_match = re.match(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", txt)
    if date_match:
        day = int(date_match.group(1))
        month = int(date_match.group(2))
        year = int(date_match.group(3))
        if year < 100:
            year += 2000
        try:
            return datetime(year, month, day, hour, minute, 0)
        except ValueError:
            return None

    return None


def clean_currency(value_str: str | None) -> float:
    """Strip non-digit characters from a currency string and return a float.

    Handles common game formats like ``"1.000.000"`` (European dot separator),
    ``"$500,000"``, and plain numeric strings.

    Args:
        value_str: Currency string to parse. Pass ``None`` or an empty string
            to get ``0.0`` back.

    Returns:
        Numeric value as a :class:`float`, or ``0.0`` if the string is empty
        or contains no digits.

    Examples:
        >>> clean_currency("1,234,567")
        1234567.0
        >>> clean_currency("$500,000")
        500000.0
        >>> clean_currency(None)
        0.0
    """
    if not value_str:
        return 0.0
    clean = re.sub(r"[^\d]", "", str(value_str))
    return float(clean) if clean else 0.0


def read_stat(soup: Any, label: str) -> str | None:
    """Read a ``<span>label</span><b>value</b>`` pair from the negotiation page.

    ``comprar_jog_lista.asp`` shows its figures this way (Estimated Transfer Value,
    Asking Price for Bid, Bids, Bids Average (Scout)); the older layout used table
    cells, which callers fall back to when this returns ``None``.

    Args:
        soup: BeautifulSoup of the negotiation page.
        label: Exact label text.

    Returns:
        The value text, or ``None`` when no such pair is on the page.
    """
    for span in soup.find_all("span"):
        if span.get_text(strip=True) == label:
            b = span.find_next_sibling("b")
            if b:
                return b.get_text(strip=True)
    return None


def read_bids_avg(soup: Any) -> str | None:
    """Read the average of the other clubs' bids; the site has renamed its label once."""
    labels = ("Average of the other clubs' bids (Scout)", "Bids Average (Scout)")
    return next((v for v in (read_stat(soup, label) for label in labels) if v is not None), None)


def read_player_name(soup: Any) -> str | None:
    """Read the player's name from a ``ver_jogador.asp`` profile page.

    The redesigned page carries it in ``<h1 class="vj-name">``; the old one in
    ``<font size="+1">``.

    Args:
        soup: BeautifulSoup of the profile page.

    Returns:
        The name, or ``None`` when the page has neither element.
    """
    node = soup.select_one("h1.vj-name") or soup.find("font", size="+1")
    return node.get_text(strip=True) if node else None


_QUALITY_SCORE_RE = re.compile(r"^(?P<tier>[A-Za-z][A-Za-z ]*?)\s*(?P<score>\d{1,3})$")


def parse_quality(text: str | None) -> tuple[str | None, int | None]:
    """Split a Quality cell into its tier name and 0-100 score.

    The redesigned profile page shows ``Excellent <b class="vj-num">78</b>`` for players
    on the transfer list, which ``get_text(strip=True)`` glues into ``"Excellent78"``.
    The tier is the tens digit of the score (Excellent = 71-80).

    Args:
        text: Cell text, with or without a space before the score.

    Returns:
        ``(tier, score)``; ``score`` is ``None`` when the cell has no number,
        and ``tier`` is ``None`` for empty text.
    """
    text = (text or "").strip()
    if not text:
        return None, None
    m = _QUALITY_SCORE_RE.match(text)
    if m:
        return m.group("tier").strip(), int(m.group("score"))
    return text, None


_FLAG_BY_COLOR = {"blue": "max", "green": "up", "red": "down"}


def parse_skill_flags(soup: Any) -> dict[str, str]:
    """Read skill state from the colour of the level word on ``ver_jogador.asp``.

    Blue = maxed, green = rose at the last training, red = dropped at the last
    training. Skills without a colour are left out.

    Args:
        soup: BeautifulSoup of a player profile page.

    Returns:
        Skill name -> ``"max"`` | ``"up"`` | ``"down"``.
    """
    flags: dict[str, str] = {}
    for tr in soup.find_all("tr"):
        # Skill row: name | bar | value | level word (in <font color=...>)
        cells = tr.find_all("td", recursive=False)
        if len(cells) != 4 or not cells[2].get_text(strip=True).isdigit():
            continue
        font = cells[3].find("font")
        flag = _FLAG_BY_COLOR.get((font.get("color") or "").lower()) if font else None
        if flag:
            flags[cells[0].get_text(strip=True)] = flag
    return flags
