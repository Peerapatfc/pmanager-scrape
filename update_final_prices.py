"""
Final price updater entry point.

Runs every 4 hours to keep player data in Supabase fresh:

- **Active listings** (deadline in the future): refreshes bid count, bid
  average, and estimated value from the negotiation page.
- **Completed listings** (deadline passed by ≥
  :data:`~src.constants.FINAL_PRICE_GRACE_HOURS` hours): fetches the sale
  price from the transfer dated on the listing's day and calculates the
  sale-to-bid ratio.

Usage::

    python update_final_prices.py
"""

import random
from datetime import datetime, timezone

from main_auto_bid import parse_db_deadline
from main_listing_history import transfer_dates
from src import constants
from src.config import config
from src.core.logger import logger
from src.core.utils import GAME_TZ, clean_currency, parse_deadline
from src.scrapers.transfer import TransferScraper
from src.services.supabase_client import SupabaseManager


def listing_deadline(text: str) -> datetime | None:
    """A stored deadline as an aware datetime, or ``None`` when it has no time.

    Rows hold ``"YYYY-MM-DD HH:MM:SS"`` or the page's own wording, both on the game clock.
    """
    stored = parse_db_deadline(text)
    if stored:
        return stored
    parsed = parse_deadline(text)
    return parsed.replace(tzinfo=GAME_TZ) if parsed else None


def plan(records: list[dict], now: datetime) -> tuple[list[dict], list[tuple[dict, datetime]]]:
    """Which rows get a page load this run.

    Returns:
        ``(listings to refresh, (closed listing, deadline) pairs to look a sale up for)``,
        capped at :data:`~src.constants.MAX_BID_REFRESHES` and
        :data:`~src.constants.MAX_PRICE_LOOKUPS`.
    """
    active, closed = [], []
    for row in records:
        text = str(row.get("deadline") or "")
        deadline = listing_deadline(text)
        if not row.get("id") or not deadline:
            continue
        if deadline > now:
            active.append((deadline, row))
        # a past "Today at ..." was written on an unknown day, so no transfer can be matched to it
        elif (
            "today" not in text.lower()
            and "tomorrow" not in text.lower()
            and (now - deadline).total_seconds() > constants.FINAL_PRICE_GRACE_HOURS * 3600
            and str(row.get("last_transfer_price") or "0") == "0"
        ):
            closed.append((row, deadline))

    active.sort(key=lambda pair: pair[0])
    # at random, so listings that never sell do not take the same slots every run
    lookups = random.sample(closed, min(len(closed), constants.MAX_PRICE_LOOKUPS))
    return [row for _, row in active[: constants.MAX_BID_REFRESHES]], lookups


def main() -> None:
    """Update active and recently-completed player listings in Supabase."""
    config.validate()

    logger.info("Starting Price Updater...")
    db = SupabaseManager()

    records = db.get_players_for_price_update()
    logger.info("Loaded %d players for price update.", len(records))

    scraper = TransferScraper(base_url="https://www.pmanager.org")
    scraper.start(headless=config.HEADLESS_MODE)

    updates_count = 0
    refreshes, lookups = plan(records, datetime.now(timezone.utc))
    logger.info("This run: %d listing(s) to refresh, %d sale(s) to look up.",
                len(refreshes), len(lookups))

    try:
        scraper.login(config.PM_USERNAME, config.PM_PASSWORD)

        # --- Active listings (deadline still in the future) ---
        for row in refreshes:
            pid = str(row["id"])
            try:
                bid_info = scraper.get_bid_info(pid)
                update_data = {}
                if bid_info["estimated_value"] > 0:
                    update_data["estimated_value"] = bid_info["estimated_value"]
                if bid_info["bids_count"]:
                    update_data["bids_count"] = str(bid_info["bids_count"])
                if bid_info["bids_avg"]:
                    update_data["bids_avg"] = bid_info["bids_avg"]
                parsed = parse_deadline(bid_info["deadline"])
                if parsed:  # never the page's "Today at": it means another day tomorrow
                    update_data["deadline"] = parsed.strftime("%Y-%m-%d %H:%M:%S")

                if update_data:
                    db.update_player(pid, update_data)
                    updates_count += 1
            except Exception as e:
                logger.debug("Error updating active player %s: %s", pid, e)

        # --- Completed listings (enough time has passed to record the sale price) ---
        for row, deadline in lookups:
            pid = str(row["id"])
            logger.info("Checking final price: %s", pid)
            price = scraper.get_player_history(pid, transfer_dates(deadline))

            if price > 0:
                update_data = {"last_transfer_price": price}

                clean_avg = clean_currency(str(row.get("bids_avg", "0")))
                update_data["sale_to_bid_ratio"] = (
                    round(price / clean_avg, 2) if clean_avg > 0 else 0
                )

                db.update_player(pid, update_data)
                updates_count += 1
                logger.info("  -> Sold: %s", price)
            else:
                logger.debug("  -> No sale on the listing's day for %s.", pid)

    except Exception as e:
        logger.error("Updater error: %s", e, exc_info=True)
    finally:
        scraper.stop()

    logger.info("Updated %d players in Supabase.", updates_count)


if __name__ == "__main__":
    main()
