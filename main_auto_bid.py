"""Auto-bid on high-profit transfer listings that are about to end.

Picks listings from ``transfer_listings`` whose forecast profit is at least
``MIN_PROFIT`` (the dashboard's "good"/brown tier and above) and whose deadline is
within ``DEADLINE_HOURS``, then opens each negotiation page and bids the low end of the
day-trade range, unless the page's own figures say it is not worth it.

Day-trade range (same rule as the extension's player.js): half of the Estimated Transfer
Value, less 20%, then less 20% (low) or 5% (high). The bid is the low end; if other clubs
already bid and their average (Scout) is above the high end, the player is skipped. A player nobody
has bid on yet is skipped too.

Safety: dry-run unless ``AUTO_BID_LIVE=true``. Funds and wage roof are checked on the page,
spending is tracked across the run, and at most ``AUTO_BID_MAX`` bids are placed per run.

Usage::

    python main_auto_bid.py            # dry-run: prints what it would bid
    AUTO_BID_LIVE=true python main_auto_bid.py
"""

import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup

from src.config import config
from src.core.logger import logger
from src.core.utils import clean_currency, read_stat
from src.scrapers.base import BaseScraper
from src.services.supabase_client import SupabaseManager

MIN_PROFIT = 3_000_000  # dashboard "good" tier (TransfersClient.tsx)
DEADLINE_HOURS = 8
DAYTRADE_BASE_CUT = 0.20  # extension/player.js
DAYTRADE_CUT = (0.20, 0.05)
GAME_TZ = ZoneInfo("Europe/Lisbon")  # same as web/src/lib/utils.ts
BASE_URL = "https://www.pmanager.org"


def parse_db_deadline(value: str | None) -> datetime | None:
    """Parse a ``transfer_listings.deadline`` value into an aware UTC datetime.

    Args:
        value: ISO / PostgreSQL timestamp; naive values are on the game clock (Lisbon).

    Returns:
        Aware UTC datetime, or ``None`` when the value is not a timestamp.
    """
    if not value or not re.match(r"^\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=GAME_TZ)
    return dt.astimezone(timezone.utc)


def daytrade_range(etv: float) -> tuple[int, int]:
    """Day-trade bid range for an Estimated Transfer Value, rounded to thousands."""
    base = etv / 2 * (1 - DAYTRADE_BASE_CUT)
    low, high = (base * (1 - c) for c in DAYTRADE_CUT)
    return round(low / 1000) * 1000, round(high / 1000) * 1000


def decide(
    *, etv: float, asking: float, bids: int, bids_avg: float, funds: float,
    committed: float, wages_sum: float, wage_roof: float, min_wage: float,
) -> tuple[int | None, str]:
    """Decide whether to bid and how much.

    Args:
        etv: Estimated Transfer Value from the page.
        asking: "Asking Price for Bid" from the page.
        bids: Number of bids so far.
        bids_avg: Average of the other clubs' bids (Scout), 0 when none.
        funds: Available Funds on the page.
        committed: Total already bid earlier in this run.
        wages_sum: Club wages sum.
        wage_roof: Club wage roof.
        min_wage: Player's minimum asked wage.

    Returns:
        ``(bid, reason)``; ``bid`` is ``None`` when the player is skipped.
    """
    if etv <= 0:
        return None, "no Estimated Transfer Value"
    low, high = daytrade_range(etv)
    if asking > high:
        return None, f"asking {asking:,.0f} above day-trade max {high:,}"
    if bids == 0:
        return None, "no bids yet"
    if bids_avg > high:
        return None, f"bids average {bids_avg:,.0f} above day-trade max {high:,}"
    bid = int(max(low, asking))
    if bid + committed > funds:
        return None, f"not enough funds ({funds - committed:,.0f} left, bid {bid:,})"
    if wage_roof and wages_sum + min_wage > wage_roof:
        return None, f"wage roof exceeded ({wages_sum + min_wage:,.0f} > {wage_roof:,.0f})"
    return bid, f"bid {bid:,} (range {low:,}-{high:,}, {bids} bids, avg {bids_avg:,.0f})"


def num_after(text: str, label: str) -> float:
    """First number printed after ``label`` in the page text (0 when absent)."""
    m = re.search(re.escape(label) + r"\s*:?\s*(-?[\d.,]+)", text)
    return clean_currency(m.group(1)) if m else 0.0


def hours_left(text: str) -> float | None:
    """Countdown shown beside DEADLINE (e.g. '6 hours 49 minutes'), in hours."""
    m = re.search(r"DEADLINE\s*((?:\d+\s*(?:days?|hours?|minutes?)\s*)+)", text, re.I)
    if not m:
        return None
    total = 0.0
    for n, unit in re.findall(r"(\d+)\s*(days?|hours?|minutes?)", m.group(1), re.I):
        total += int(n) * {"d": 24, "h": 1, "m": 1 / 60}[unit[0].lower()]
    return total


def candidates(now: datetime) -> list[dict]:
    """Listings worth a look: profit >= MIN_PROFIT and deadline within the window."""
    rows = SupabaseManager().client.table("transfer_listings").select(
        "id,name,forecast_profit,deadline,url"
    ).gte("forecast_profit", MIN_PROFIT).execute().data or []
    out = []
    for r in rows:
        dl = parse_db_deadline(r.get("deadline"))
        if dl and now < dl <= now + timedelta(hours=DEADLINE_HOURS):
            out.append({**r, "dl": dl})
    return sorted(out, key=lambda r: -float(r["forecast_profit"]))


def place_bid(page, amount: int) -> None:
    """Fill the bid box (first non-wage text/number input) and press Offer."""
    box = None
    for el in page.query_selector_all("form input"):
        t = (el.get_attribute("type") or "").lower()
        ident = f"{el.get_attribute('name')} {el.get_attribute('id')}"
        if t in ("text", "number", "") and not re.search(r"wage|sal|ordenado", ident, re.I):
            box = el
            break
    if box is None:
        raise RuntimeError("bid input not found")
    box.fill(str(amount))
    offer = page.locator("button, input[type=submit]").filter(has_text=re.compile(r"^\s*Offer\s*$", re.I))
    if offer.count() == 0:
        offer = page.locator("input[type=submit][value='Offer']")
    if offer.count() == 0:
        raise RuntimeError("Offer button not found")
    offer.first.click()
    page.wait_for_load_state("networkidle")


def main() -> None:
    """Scan candidates and bid (or print, in dry-run)."""
    config.validate()
    live = os.getenv("AUTO_BID_LIVE", "").lower() == "true"
    max_bids = int(os.getenv("AUTO_BID_MAX", "5"))
    now = datetime.now(timezone.utc)
    todo = candidates(now)
    logger.info("%s mode: %d candidate(s) with profit >= %s ending within %dh.",
                "LIVE" if live else "DRY-RUN", len(todo), f"{MIN_PROFIT:,}", DEADLINE_HOURS)
    if not todo:
        return

    scraper = BaseScraper(base_url=BASE_URL)
    scraper.start(headless=True)
    committed, placed = 0.0, 0
    try:
        scraper.login(config.PM_USERNAME, config.PM_PASSWORD)
        page = scraper.page
        page.on("dialog", lambda d: d.accept())
        for c in todo:
            if placed >= max_bids:
                logger.info("Reached AUTO_BID_MAX=%d, stopping.", max_bids)
                break
            name, url = c["name"], f"{BASE_URL}/comprar_jog_lista.asp?jg_id={c['id']}"
            try:
                page.goto(url)
                page.wait_for_load_state("domcontentloaded")
                if "comprar_jog_lista" not in page.url:
                    logger.info("%s: skip, page moved to %s (already bid or no longer for sale).", name, page.url)
                    continue
                text = page.inner_text("body")
                left = hours_left(text)
                if left is not None and left > DEADLINE_HOURS:
                    logger.info("%s: skip, %.1f h left on the page.", name, left)
                    continue
                if left is None and c["dl"] <= datetime.now(timezone.utc):
                    logger.info("%s: skip, deadline passed.", name)
                    continue
                soup = BeautifulSoup(page.content(), "html.parser")
                stat = lambda *labels: next((v for v in (read_stat(soup, lb) for lb in labels) if v is not None), None)  # noqa: E731
                bid, why = decide(
                    etv=clean_currency(stat("Estimated Transfer Value") or "0"),
                    asking=clean_currency(stat("Asking Price for Bid") or "0"),
                    bids=int(clean_currency(stat("Bids") or "0")),
                    bids_avg=clean_currency(stat("Bids Average (Scout)", "Average of the other clubs' bids (Scout)") or "0"),
                    funds=num_after(text, "Available Funds"),
                    committed=committed,
                    wages_sum=num_after(text, "Wages Sum"),
                    wage_roof=num_after(text, "Wage Roof of Club"),
                    min_wage=num_after(text, "Minimum Asked Wage"),
                )
                if bid is None:
                    logger.info("%s: skip, %s.", name, why)
                    continue
                if not live:
                    logger.info("%s: WOULD %s (forecast profit %s).", name, why, f"{float(c['forecast_profit']):,.0f}")
                    continue
                if not page.query_selector("form input"):
                    logger.info("%s: skip, no bid form on the page.", name)
                    continue
                place_bid(page, bid)
                committed += bid
                placed += 1
                logger.info("%s: BID PLACED, %s. Page now: %s | %s", name, why, page.url,
                            page.inner_text("body")[:200].replace("\n", " "))
            except Exception as e:  # one bad page must not stop the rest
                logger.error("%s: failed: %s", name, e)
    finally:
        scraper.stop()
    logger.info("Done: %d bid(s) placed, %s committed.", placed, f"{committed:,.0f}")


if __name__ == "__main__":
    main()
