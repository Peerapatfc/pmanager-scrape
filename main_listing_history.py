"""Record how each transfer listing ended: its last figures before the deadline and the sale price.

One ``listing_history`` row per listing, keyed by ``(player_id, deadline)``.
"""

import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

from bs4 import BeautifulSoup

from main_auto_bid import (
    BASE_URL,
    GAME_TZ,
    PAGE_DELAY,
    load_negotiation,
    parse_db_deadline,
    write_check_output,
)
from src.config import config
from src.constants import FINAL_PRICE_GRACE_HOURS
from src.core.logger import logger
from src.core.utils import clean_currency, read_stat
from src.scrapers.base import BaseScraper
from src.services.supabase_client import SupabaseManager

SNAPSHOT_MINUTES = 30
SNAPSHOTS_PER_RUN = 150  # listings can end hundreds at once; more than this does not fit the job's 10 minutes
SALES_PER_RUN = 30  # closed listings looked up per run
RECHECK_HOURS = 12  # wait before looking a listing up again, so pending ones do not fill every run
GIVE_UP_DAYS = 14  # a listing whose history still cannot be read after this stays open and is not retried
FETCH_SIZE = 1000  # most rows one Supabase request returns
UNSOLD_AFTER_DAYS = 3  # days after the deadline date without a transfer before a listing counts as unsold


def due_snapshots(rows: list[dict], now: datetime, minutes: int = SNAPSHOT_MINUTES) -> list[dict]:
    """Listings ending within ``minutes``, each with its parsed deadline under ``dl``.

    At most ``SNAPSHOTS_PER_RUN``, the highest Estimated Transfer Values, returned in deadline order: a run takes minutes,
    so a listing read out of order can close before its turn.
    """
    out = []
    for r in rows:
        dl = parse_db_deadline(r.get("deadline"))
        if dl and now < dl <= now + timedelta(minutes=minutes):
            out.append({**r, "dl": dl})
    out.sort(key=lambda r: -float(r.get("estimated_value") or 0))
    return sorted(out[:SNAPSHOTS_PER_RUN], key=lambda r: r["dl"])


def _listing_fields(row: dict, now: datetime) -> dict:
    """The columns that come from the ``transfer_listings`` row."""
    return {
        "player_id": str(row["id"]),
        "deadline": row["dl"].isoformat(),
        **{key: row.get(key) for key in ("name", "position", "age", "quality", "potential")},
        "captured_at": now.isoformat(),
    }


def market_record(row: dict, now: datetime) -> dict:
    """Row for a listing we already bid on: its negotiation page redirects, so the market figures are used."""
    record = _listing_fields(row, now)
    for key in ("estimated_value", "asking_price"):
        if row.get(key) is not None:
            record[key] = int(row[key])
    return record


def snapshot_record(row: dict, soup: BeautifulSoup, now: datetime) -> dict | None:
    """Row to upsert from a negotiation page, or ``None`` when it shows no Estimated Transfer Value.

    A figure missing from the page is left out, so it cannot overwrite an earlier snapshot.
    """
    etv = read_stat(soup, "Estimated Transfer Value")
    if etv is None:
        return None
    record = {**_listing_fields(row, now), "estimated_value": int(clean_currency(etv))}
    for key, labels in (
        ("asking_price", ("Asking Price for Bid",)),
        ("bids_count", ("Bids",)),
        ("bids_avg", ("Bids Average (Scout)", "Average of the other clubs' bids (Scout)")),
    ):
        value = next((v for v in (read_stat(soup, lb) for lb in labels) if v is not None), None)
        if value is not None:
            record[key] = int(clean_currency(value))
    return record


def parse_transfers(html: str) -> list[tuple[date, int, str, str | None]] | None:
    """``(date, value, buyer, buyer team id)`` rows of the Transfers table on ``marcos_jog.asp``.

    ``None`` when there is no table, or it has rows and none can be parsed.
    """
    soup = BeautifulSoup(html, "html.parser")
    header = next((d for d in soup.find_all("div", id="tabela_titulo") if "Transfers" in d.get_text(strip=True)), None)
    if header is None:
        return None
    if any("no records yet" in n.get_text() for n in header.find_next_siblings("center", limit=1)):
        return []  # never transferred; without this he would stay open instead of becoming unsold
    table = header.find_next("table", class_="table_border")
    if table is None:
        return None
    out = []
    rows = table.find_all("tr", class_=["list1", "list2"])
    for row in rows:
        cols = [c.get_text(strip=True) for c in row.find_all("td")]
        if len(cols) < 4:
            continue
        try:
            when = datetime.strptime(cols[0], "%d/%m/%Y").date()
        except ValueError:
            continue
        link = row.find_all("td")[2].find("a", href=True)  # the "To" column: the buyer
        team_id = re.search(r"equipa=(\d+)", link["href"]) if link else None
        out.append((when, int(clean_currency(cols[3])), cols[2], team_id.group(1) if team_id else None))
    return out if out or not rows else None


def transfer_dates(deadline: datetime) -> list[date]:
    """Days a sale of this listing can be dated, most likely first.

    The game moves a sold player at the next 10-minute mark after the deadline. For a deadline
    exactly on a mark it is unknown whether that mark or the following one applies, so the
    deadline day and the next are both accepted.
    """
    end = deadline.astimezone(GAME_TZ).replace(second=0, microsecond=0)
    if end.minute % 10 == 0:
        return [end.date(), end.date() + timedelta(days=1)]
    return [(end + timedelta(minutes=10 - end.minute % 10)).date()]


def match_sale(transfers: list[tuple[date, int, str, str | None]] | None, deadline: datetime, today: date) -> dict | None:
    """Outcome of one listing: sold, unsold, or ``None`` to keep it open and look again later."""
    if transfers is None:
        return None
    end = deadline.astimezone(GAME_TZ).date()
    for day in transfer_dates(deadline):  # the earlier day first: a transfer a day later may be a resale
        for when, value, buyer, buyer_id in transfers:
            if when == day:
                return {"status": "sold", "sale_price": value, "sale_date": when.isoformat(),
                        "buyer_team": buyer, "buyer_team_id": buyer_id}
    if (today - end).days >= UNSOLD_AFTER_DAYS:
        return {"status": "unsold"}
    return None


def fetch_listings(client) -> list[dict]:
    """Every ``transfer_listings`` row, read in requests of ``FETCH_SIZE``."""
    rows: list[dict] = []
    while True:
        batch = client.table("transfer_listings").select(
            "id,name,position,age,quality,potential,deadline,estimated_value,asking_price"
        ).order("id").range(len(rows), len(rows) + FETCH_SIZE - 1).execute().data or []
        rows += batch
        if len(batch) < FETCH_SIZE:
            return rows


def pending_sales(client, now: datetime) -> list[dict]:
    """Closed ``listing_history`` rows due for a sale lookup, never checked first."""

    def stamp(ago: timedelta) -> str:
        return (now - ago).strftime("%Y-%m-%dT%H:%M:%SZ")

    return client.table("listing_history").select("player_id,name,deadline").eq("status", "open").lt(
        "deadline", stamp(timedelta(hours=FINAL_PRICE_GRACE_HOURS))
    ).gt("deadline", stamp(timedelta(days=GIVE_UP_DAYS))).or_(
        f'checked_at.is.null,checked_at.lt."{stamp(timedelta(hours=RECHECK_HOURS))}"'
    ).order("checked_at", nullsfirst=True).order("deadline").limit(SALES_PER_RUN).execute().data or []


def read_transfers(page, player_id: str) -> list[tuple[date, int, str, str | None]] | None:
    """Open the player's history page and parse its Transfers table."""
    page.goto(f"{BASE_URL}/marcos_jog.asp?jog_id={player_id}")
    try:
        page.wait_for_selector("div#tabela_titulo", timeout=3000)
    except Exception as e:
        logger.debug("No history header for %s: %s", player_id, e)
    return parse_transfers(page.content())


def process(page, snapshots: list[dict], open_sales: list[dict], table, dry_run: bool) -> tuple[int, int]:
    """Take the snapshots, then settle the closed listings.

    Args:
        page: Logged-in Playwright page.
        snapshots: Listings from ``due_snapshots``.
        open_sales: ``listing_history`` rows still ``open`` past the grace period.
        table: Supabase ``listing_history`` table.
        dry_run: Read and log only.

    Returns:
        ``(snapshots taken, sales settled)``.
    """
    taken = settled = 0
    for row in snapshots:  # first: these listings are about to close
        name = row.get("name")
        if datetime.now(timezone.utc) >= row["dl"]:  # its negotiation page no longer shows any figures
            logger.info("%s: closed before its turn.", name)
            continue
        try:
            time.sleep(PAGE_DELAY)
            loaded = load_negotiation(page, f"{BASE_URL}/comprar_jog_lista.asp?jg_id={row['id']}", name)
            if loaded is None:
                if "alterar_jog" in page.url:  # we have a bid on him
                    if not dry_run:
                        table.upsert(market_record(row, datetime.now(timezone.utc)),
                                     on_conflict="player_id,deadline", ignore_duplicates=True).execute()
                    logger.info("%s: saved from the market row.", name)
                    taken += 1
                continue
            record = snapshot_record(row, loaded[1], datetime.now(timezone.utc))
            if record is None:
                continue
            logger.info("%s: snapshot, asking %s, %s bids, average %s.", name, record.get("asking_price"),
                        record.get("bids_count"), record.get("bids_avg"))
            if not dry_run:
                table.upsert(record, on_conflict="player_id,deadline").execute()
            taken += 1
        except Exception as e:  # one bad page must not stop the rest
            logger.error("%s: snapshot failed: %s", name, e)

    for row in open_sales:
        name, result = row.get("name"), None
        try:
            time.sleep(PAGE_DELAY)
            result = match_sale(read_transfers(page, row["player_id"]), parse_db_deadline(row["deadline"]),
                                datetime.now(GAME_TZ).date())
            if result is None:
                logger.info("%s: no sale seen yet.", name)
            else:
                logger.info("%s: %s %s", name, result["status"], result.get("sale_price", ""))
        except Exception as e:
            logger.error("%s: sale lookup failed: %s", name, e)
        try:
            if not dry_run:  # checked_at also on failure, so one bad page goes to the back of the queue
                values = {**(result or {}), "checked_at": datetime.now(timezone.utc).isoformat()}
                table.update(values).eq("player_id", row["player_id"]).eq("deadline", row["deadline"]).execute()
            settled += result is not None
        except Exception as e:
            logger.error("%s: could not save the sale lookup: %s", name, e)
    return taken, settled


def main(check: bool = False) -> None:
    """Record the listings ending soon and the outcome of closed ones.

    Args:
        check: Only report whether there is anything to do (no browser), so the workflow can skip
            installing Playwright.
    """
    config.validate()
    dry_run = os.getenv("LISTING_HISTORY_DRY_RUN", "").lower() == "true"
    minutes = int(os.getenv("LISTING_HISTORY_MINUTES") or SNAPSHOT_MINUTES)  # set for manual test runs only
    now = datetime.now(timezone.utc)
    client = SupabaseManager().client
    snapshots = due_snapshots(fetch_listings(client), now, minutes)
    open_sales = pending_sales(client, now)
    logger.info("%s: %d listing(s) ending within %d min, %d closed to look up.",
                "CHECK" if check else "DRY-RUN" if dry_run else "RUN", len(snapshots), minutes, len(open_sales))
    if check:
        write_check_output(bool(snapshots or open_sales))
        return
    if not snapshots and not open_sales:
        return

    scraper = BaseScraper(base_url=BASE_URL)
    scraper.start(headless=True)
    try:
        scraper.login(config.PM_USERNAME, config.PM_PASSWORD)
        taken, settled = process(scraper.page, snapshots, open_sales, client.table("listing_history"), dry_run)
    finally:
        scraper.stop()
    logger.info("Done: %d snapshot(s), %d sale(s) settled.", taken, settled)


if __name__ == "__main__":
    main(check="--check" in sys.argv[1:])
