"""
Transfer market scraper entry point.

Scrapes the full PManager transfer market, calculates ROI and profit
metrics for each listing, then uploads the results to Supabase:

- ``transfer_listings`` table: all current market opportunities (ended ones are deleted).
- ``players`` table: player attributes upserted from the same run.

A CSV backup is also written to ``transfer_targets_all.csv``.

Usage::

    python main_all_transfer.py
"""

import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

import numpy as np
import pandas as pd

from src import constants
from src.config import config
from src.core.logger import logger
from src.core.utils import clean_currency, parse_deadline
from src.scrapers.transfer import (
    LoggedOutError,
    RateLimitError,
    TransferScraper,
    meets_scrape_criteria,
    profile_unchanged,
)
from src.services.supabase_client import SupabaseManager


#: Consecutive rate-limited players (after retries) that abort the run.
RATE_LIMIT_ABORT_STREAK = 5

#: New logins allowed per run after the site ends the session.
MAX_RELOGINS = 3


def log_in(scraper: TransferScraper) -> None:
    """Log in with the browser; pages are then fetched over HTTP with its cookies."""
    scraper.login(config.PM_USERNAME, config.PM_PASSWORD)
    scraper.enable_http()


def main() -> None:
    """Run the full transfer market scrape and upload results to Supabase."""
    config.validate()
    db = SupabaseManager()

    scraper = TransferScraper(base_url="https://www.pmanager.org")
    scraper.start(headless=config.HEADLESS_MODE)

    all_results = []
    rejected: set[str] = set()  # read fine, but outside the scrape criteria
    rate_limited = False

    try:
        log_in(scraper)
        logger.info("Starting 'All Players' Scrape...")
        # Only players with quality above Good OR potential above Passable (two searches, merged).
        player_ids = []
        for url in scraper.criteria_search_urls():
            player_ids.extend(scraper.search_transfer_list(search_url=url, max_pages=150))
        player_ids = list(dict.fromkeys(player_ids))
        logger.info("Players matching quality/potential criteria: %d", len(player_ids))
        stored = db.get_stored_profiles(player_ids)
        logger.info(
            "Profile pages skipped (age and skills unchanged): %d",
            sum(pid in scraper.listed and profile_unchanged(row, scraper.listed[pid]) for pid, row in stored.items()),
        )
        estimates = db.get_stored_estimates(player_ids)
        logger.info(
            "Price pages skipped (listed before, unchanged, no bids): %d",
            sum(scraper.reuses_price(pid, stored.get(pid), estimates.get(pid)) for pid in player_ids),
        )

        # Circuit breaker: once the site keeps refusing (429 after retries) on several players in a
        # row, stop hammering it and fail the run instead of saving a near-empty result.
        lock = threading.Lock()
        abort = threading.Event()
        streak = 0
        logged_out = threading.Event()
        unread: list[str] = []  # players left when the session ended

        def process(pid: str) -> dict | None:
            nonlocal streak
            if abort.is_set():
                return None
            if scraper.is_blocked():
                abort.set()
                return None
            if logged_out.is_set():
                unread.append(pid)
                return None
            logger.info("Get details: %s", pid)
            try:
                details = scraper.get_player_details(pid, stored.get(pid), estimates.get(pid))
                with lock:
                    streak = 0
            except LoggedOutError as e:
                logger.warning("%s", e)
                logged_out.set()
                unread.append(pid)
                return None
            except RateLimitError as e:
                logger.error("Failed to get details for player %s: %s", pid, e)
                with lock:
                    streak += 1
                    if streak >= RATE_LIMIT_ABORT_STREAK:
                        abort.set()
                return None
            except Exception as e:
                logger.error("Failed to get details for player %s: %s", pid, e)
                return None

            # The site's search is the coarse filter; confirm on the real tiers.
            if not meets_scrape_criteria(details.get("Quality"), details.get("Potential")):
                logger.info(
                    "Skip %s: quality=%s potential=%s", pid, details.get("Quality"), details.get("Potential")
                )
                rejected.add(pid)
                return None

            # Calculate market metrics
            if "estimated_value" in details and "asking_price" in details:
                est = details["estimated_value"]
                ask = details["asking_price"]
                details["value_diff"] = est - ask

                bids_avg = 0.0
                if "bids_avg" in details:
                    bids_avg = clean_currency(str(details["bids_avg"]))

                # What buying really costs: the asking price, or the bids average when bidding has
                # already pushed past it (the game shows an asking price of 0 for some listings).
                cost_price = max(ask, bids_avg)

                if cost_price > 0:
                    details["roi"] = round(((est - cost_price) / cost_price) * 100, 2)
                else:
                    details["roi"] = 0

                # Conservative resale forecast:
                #   forecast_sell = (estimated_value / DIVISOR) * MULTIPLIER
                details["forecast_sell"] = (
                    (est / constants.FORECAST_SELL_DIVISOR) * constants.FORECAST_SELL_MULTIPLIER
                )
                details["forecast_profit"] = details["forecast_sell"] - cost_price

            # Convert raw deadline text → ISO timestamp string
            raw_deadline = details.get("deadline", "")
            parsed = parse_deadline(raw_deadline)
            details["deadline"] = parsed.strftime("%Y-%m-%d %H:%M:%S") if parsed else None

            return details

        # Player pages are plain HTML, so a few threads fetch them at once.
        # PM_WORKERS=1 is the sequential fallback if the site starts refusing requests.
        # Requests are also spaced PM_REQUEST_DELAY seconds apart in total (see TransferScraper).
        workers = int(os.getenv("PM_WORKERS", "2"))
        pending = player_ids
        for logins_left in range(MAX_RELOGINS, -1, -1):
            with ThreadPoolExecutor(max_workers=workers) as pool:
                all_results.extend(details for details in pool.map(process, pending) if details)
            if not unread or abort.is_set():
                break
            if not logins_left:
                logger.error("Still logged out after %d new logins: %d players not read.", MAX_RELOGINS, len(unread))
                break
            # Here, not in process(): the browser only works from the main thread.
            logger.warning("Session ended with %d players left; logging in again.", len(unread))
            log_in(scraper)
            pending = unread.copy()
            unread.clear()
            logged_out.clear()

        if abort.is_set():
            logger.error(
                "Aborting: the site is blocking requests (HTTP 429). Not saving %d partial results.",
                len(all_results),
            )
            rate_limited = True

    except Exception as e:
        logger.error("Global scraper error: %s", e, exc_info=True)
    finally:
        scraper.stop()

    if rate_limited:
        sys.exit(1)

    if not all_results:
        logger.warning("No results found.")
        return

    # Process data
    df = pd.DataFrame(all_results)
    df.replace([np.inf, -np.inf], 0, inplace=True)
    numeric_cols = df.select_dtypes(include=[np.number]).columns
    df[numeric_cols] = df[numeric_cols].fillna(0)
    # Convert any remaining NaN in non-numeric columns to None (→ SQL NULL)
    df = df.where(pd.notnull(df), other=None)

    # Save CSV backup
    csv_file = "transfer_targets_all.csv"
    df.to_csv(csv_file, index=False)
    logger.info("Saved CSV to %s", csv_file)

    # Upload to Supabase
    # Transfer listings
    market_cols = [
        "id", "name", "position", "age", "Quality", "quality_score", "Potential",
        "estimated_value", "asking_price", "value_diff", "roi",
        "forecast_sell", "forecast_profit", "deadline", "url",
    ]
    existing_mcols = [c for c in market_cols if c in df.columns]
    df_market = df[existing_mcols].copy()
    df_market["last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Players whose page failed this run stay in listed_ids, so their previous row is kept.
    db.sync_transfer_listings(df_market.to_dict(orient="records"), set(player_ids) - rejected)

    # All players (attributes only — no financial columns)
    drop_cols = [
        "estimated_value", "asking_price", "buy_price", "value_diff",
        "roi", "forecast_sell", "forecast_profit",
    ]
    attr_cols = [c for c in df.columns if c not in drop_cols]
    db.upsert_players(df[attr_cols].to_dict(orient="records"))


if __name__ == "__main__":
    main()
