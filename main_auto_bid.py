"""Auto-bid on transfer listings that are about to end.

Picks listings from ``transfer_listings`` with an Estimated Transfer Value above ``ETV_MIN``, whose asking price leaves
at least ``MIN_ROOM`` (1M) under the highest bid (``max_bid``) and whose deadline falls to this run (``deadline_window``). It waits until
``LEAD_MINUTES`` before each deadline, logs in again, opens the negotiation page and bids just above the most the best other bid can be
(``others_best``, lowered to what past sales show when that is less), with no margin on top, at most
``max_bid``, unless the page's own figures say it is not worth it.

Day-trade range (same rule as the extension's player.js): half of the Estimated Transfer
Value, less 20%, then less 20% (low) or 5% (high). Every other bid is at least the asking price, so the best of them is at
most bids x average - (bids - 1) x asking (at least 50,000 each). Past sales in listing_history cap it at the
average x the 90th percentile of sale/average for that number of bids (the wider group 2-3 or 4+ while that number has
under 10 sales), from past sales of the same kind: with a minimum price, or without one (asking 50,000 or less). We bid
exactly that, never below the asking price and never above 55% of the Estimated Transfer Value
(``max_bid``; an asking price above it is skipped). If other clubs already bid and their average (Scout) is above that
price, the player is skipped. A player nobody has bid on yet gets an opening bid of the asking price (at least 50,000)
plus a random 1-5%.

Players with fewer than 3 transfers in the last 365 days (Transfer Compare page) are skipped. Players under 20 with potential below Good (or unknown) are skipped. There is no upper limit on the Estimated Transfer Value or the bid beyond the available funds and the wage roof. Safety: dry-run unless ``AUTO_BID_LIVE=true``. Funds and wage roof are checked on the page,
spending is tracked across the run, so the number of bids per run is limited only by the funds left.

Usage::

    python main_auto_bid.py            # dry-run: prints what it would bid
    AUTO_BID_LIVE=true python main_auto_bid.py
    python main_auto_bid.py --check    # no browser: logs the candidates, writes found=true|false to $GITHUB_OUTPUT
"""

import os
import random
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

from src.config import config
from src.core.logger import logger
from src.core.utils import clean_currency, read_stat
from src.scrapers.base import BaseScraper
from src.services.supabase_client import SupabaseManager

MIN_ROOM = 1_000_000  # candidate floor: the highest bid (max_bid) less the asking price
LEAD_MINUTES = 5  # bid this long before the deadline
SLOT_MINUTES = 15  # how often a run is started: must match the auto_bid cron in the dispatcher worker
START_LATE_MINUTES = 5  # a run may start this late and still wake for its first listing on time
TEST_MINUTES = int(os.getenv("AUTO_BID_DEADLINE_MINUTES") or 0)  # manual test runs only: look this far ahead, no waiting
MAX_LEFT_MINUTES = max(30, TEST_MINUTES)  # the page showing more time left than this means the stored deadline is stale
# Quality / potential scale, lowest first (extension/rating.js)
QUALITY = ["Terrible", "Very Bad", "Bad", "Low", "Passable", "Good", "Very Good", "Excellent", "Formidable", "World Class"]
YOUNG_AGE = 20  # under this age, potential must be at least MIN_YOUNG_POTENTIAL
MIN_YOUNG_POTENTIAL = "Good"
MIN_SALES_365 = 3  # transfers of the player himself in the last 365 days (comparar_transf.asp), else his ETV is stale
ETV_MIN = 10_000_000  # skip players whose Estimated Transfer Value is not above this
MAX_BID_ETV_SHARE = 0.55  # highest bid (and highest asking price) we accept, as a share of the Estimated Transfer Value
DAYTRADE_BASE_CUT = 0.20  # extension/player.js
DAYTRADE_CUT = (0.20, 0.05)
PAGE_DELAY = 1.0  # seconds between candidates: pages opened back to back came back without their figures
PAGE_RETRY_WAIT = 5.0  # seconds before the one reload of a negotiation page that shows no Estimated Transfer Value
MIN_BID = 50_000  # lowest bid the game accepts (seen as the asking price of listings nobody has bid on)
RATIO_PERCENTILE = 0.9  # past sales: share that went for no more than average bid x the ratio we take
MIN_RATIO_SAMPLES = 10  # fewer sales than this in a bid group and the formula is used alone
OVERBID_RANGE = (0.01, 0.05)  # random margin on an opening bid, so our offers are not a fixed pattern
GAME_TZ = ZoneInfo("Europe/Lisbon")  # same as web/src/lib/utils.ts
BASE_URL = "https://www.pmanager.org"
OWNER_TZ = ZoneInfo("Asia/Bangkok")  # times in the Telegram message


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


def max_bid(etv: float) -> int:
    """Highest bid (and highest asking price) we accept: ``MAX_BID_ETV_SHARE`` of the Estimated Transfer Value,
    rounded to thousands."""
    return round(etv * MAX_BID_ETV_SHARE / 1000) * 1000


def others_best(bids: int, bids_avg: float, asking: float) -> float:
    """Most the best other bid can be: every one of them is at least the asking price."""
    return bids * bids_avg - (bids - 1) * asking


def bid_groups(bids: int, asking: float | None = None) -> tuple[str, str]:
    """Groups of past sales to compare with, best first: this number of bids (10+ together), then the wider group.
    Listings without a minimum price sell differently, so they have groups of their own."""
    kind = " no-min" if asking is not None and asking <= MIN_BID else ""
    return ("10+" if bids >= 10 else str(bids)) + kind, ("1" if bids == 1 else "2-3" if bids <= 3 else "4+") + kind


def ratio_for(ratios: dict[str, float], bids: int, asking: float | None = None) -> float | None:
    """The ratio of the best group that has enough sales (``sale_ratios`` leaves the others out)."""
    return next((ratios[key] for key in bid_groups(bids, asking) if key in ratios), None)


def sale_ratios(rows: list[dict]) -> dict[str, float]:
    """``RATIO_PERCENTILE`` of sale price / average bid per bid group, for groups with enough sales."""
    groups: dict[str, list[float]] = {}
    for r in rows:
        if r.get("bids_count") and r.get("bids_avg") and r.get("sale_price"):
            for key in set(bid_groups(r["bids_count"], r.get("asking_price"))):
                groups.setdefault(key, []).append(float(r["sale_price"]) / float(r["bids_avg"]))
    out = {}
    for key, values in groups.items():
        if len(values) < MIN_RATIO_SAMPLES:
            continue
        values.sort()
        at = (len(values) - 1) * RATIO_PERCENTILE  # interpolated like Postgres percentile_cont
        low, high = values[int(at)], values[min(int(at) + 1, len(values) - 1)]
        out[key] = low + (at - int(at)) * (high - low)
    return out


def load_sale_ratios() -> dict[str, float]:
    """Ratios from the sales in ``listing_history``; empty (formula only) when they cannot be read."""
    try:
        client = SupabaseManager().client
        rows: list[dict] = []
        while True:
            page = client.table("listing_history").select("bids_count,bids_avg,sale_price,asking_price").eq(
                "status", "sold").order("deadline").order("player_id").range(len(rows), len(rows) + 999).execute().data or []
            rows.extend(page)
            if len(page) < 1000:
                return sale_ratios(rows)
    except Exception as exc:  # the bot must still bid when this table is unavailable
        logger.warning("Past sales not readable (%s); bidding by the formula alone.", exc)
        return {}


def daytrade_range(etv: float) -> tuple[int, int]:
    """Day-trade bid range for an Estimated Transfer Value, rounded to thousands."""
    base = etv / 2 * (1 - DAYTRADE_BASE_CUT)
    low, high = (base * (1 - c) for c in DAYTRADE_CUT)
    return round(low / 1000) * 1000, round(high / 1000) * 1000


def decide(
    *, etv: float, asking: float | None, bids: int, bids_avg: float, funds: float,
    committed: float, wages_sum: float, wage_roof: float, min_wage: float, rng=random,
    ratios: dict[str, float] | None = None,
) -> tuple[int | None, str]:
    """Decide whether to bid and how much.

    Args:
        etv: Estimated Transfer Value from the page.
        asking: "Asking Price for Bid" from the page; ``None`` when the page does not show it, 0 when it shows "0 baht".
        bids: Number of bids so far.
        bids_avg: Average of the other clubs' bids (Scout), 0 when none.
        funds: Available Funds on the page.
        committed: Total already bid earlier in this run (taken off the funds when limiting the ETV).
        wages_sum: Club wages sum.
        wage_roof: Club wage roof.
        min_wage: Player's minimum asked wage.
        rng: Source of the random margin (``uniform(a, b)``); tests pass a fixed one.
        ratios: Sale price / average bid per bid group from past sales (``sale_ratios``); it can only lower the
            estimate of the best other bid, never raise it.

    Returns:
        ``(bid, reason)``; ``bid`` is ``None`` when the player is skipped.
    """
    if etv <= 0:
        return None, "no Estimated Transfer Value"
    if etv <= ETV_MIN:
        return None, f"Estimated Transfer Value {etv:,.0f} not above {ETV_MIN:,}"
    low, high = daytrade_range(etv)
    if asking is None:  # label missing on the page; a listed "0 baht" is a real asking price (seller set no minimum)
        return None, "asking price not readable"
    by_sales = ""
    ceiling = max_bid(etv)
    if asking > ceiling:  # the bid cannot be below the asking price nor above the ceiling
        return None, f"asking {asking:,.0f} above the highest bid ({ceiling:,})"
    if bids == 0:
        # nobody has bid: open at the asking price (at least MIN_BID) plus the usual random 1-5%
        bid = int(round(max(asking, MIN_BID) * (1 + rng.uniform(*OVERBID_RANGE))))
    else:
        if bids_avg > ceiling:
            return None, f"bids average {bids_avg:,.0f} above the highest bid ({ceiling:,})"
        if bids_avg <= 0:
            return None, "bids average not readable"
        # Bid above the best the other clubs can have offered, but never above the ceiling and never below the
        # page's own asking price (the minimum the game accepts).
        best = others_best(bids, bids_avg, max(asking, MIN_BID))  # nobody can bid under MIN_BID
        ratio = ratio_for(ratios or {}, bids, asking)
        if ratio and bids_avg * ratio < best:
            best, by_sales = bids_avg * ratio, f", capped by past sales x{ratio:.2f}"
        total = round(best / 1000) * 1000
        bid = int(max(min(total, ceiling), asking))
    if bid + committed > funds:
        return None, f"not enough funds ({funds - committed:,.0f} left, bid {bid:,})"
    if wage_roof and wages_sum + min_wage > wage_roof:
        return None, f"wage roof exceeded ({wages_sum + min_wage:,.0f} > {wage_roof:,.0f})"
    return bid, f"bid {bid:,} (day-trade range {low:,}-{high:,}, {bids} bids, avg {bids_avg:,.0f}{by_sales})"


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


def skip_young_low_potential(age: object, potential: str | None) -> bool:
    """True for a player under 20 whose potential is below Good (or not known)."""
    try:
        years = int(age)
    except (TypeError, ValueError):
        return False
    if years >= YOUNG_AGE:
        return False
    pot = (potential or "").strip()
    return pot not in QUALITY or QUALITY.index(pot) < QUALITY.index(MIN_YOUNG_POTENTIAL)


def recent_sales(text: str, today: date, days: int = 365) -> list[int] | None:
    """Values of the player's own transfers in the last ``days`` days, from ``comparar_transf.asp`` text.

    The page lists his last 10 transfers as ``<value> baht <dd/mm/yyyy>`` under "LAST 10 TRANSFERS".

    Args:
        text: Visible text of the Transfer Compare page.
        today: Today's date on the game clock.
        days: Look-back window.

    Returns:
        Values inside the window (empty list when none), or ``None`` when the list is not on the page.
    """
    i = text.upper().find("LAST 10 TRANSFERS")
    if i < 0:
        return None
    end = text.find("STATS", i)
    block = text[i:end if end > i else None]
    rows = re.findall(r"([\d.]+)\s*baht\s+(\d{2})/(\d{2})/(\d{4})", block)
    if not rows:
        return None
    out = []
    for v, d, m, y in rows:
        when = date(int(y), int(m), int(d))
        if 0 <= (today - when).days <= days:
            out.append(int(v.replace(".", "")))
    return out


def deadline_window(now: datetime) -> tuple[datetime, datetime]:
    """Deadlines ``(after, until]`` this run bids on. Runs start every ``SLOT_MINUTES`` and overlap while they wait, so
    each takes its own slice of time and no listing is bid on twice; the slice starts late enough to wake on time."""
    if TEST_MINUTES:
        return now, now + timedelta(minutes=TEST_MINUTES)
    slot = now.replace(minute=now.minute - now.minute % SLOT_MINUTES, second=0, microsecond=0)
    after = slot + timedelta(minutes=START_LATE_MINUTES + LEAD_MINUTES)
    return after, after + timedelta(minutes=SLOT_MINUTES)


def seconds_until_bid(deadline: datetime, now: datetime) -> float:
    """How long to wait before bidding: until ``LEAD_MINUTES`` before the deadline (a test run never waits)."""
    if TEST_MINUTES:
        return 0
    return max(0.0, (deadline - timedelta(minutes=LEAD_MINUTES) - now).total_seconds())


def candidates(now: datetime) -> list[dict]:
    """Listings worth a look: ETV above ``ETV_MIN``, ``MIN_ROOM`` under the highest bid and a deadline in ``deadline_window``,
    earliest deadline first, most room first among equals."""
    after, until = deadline_window(now)
    client = SupabaseManager().client
    rows: list[dict] = []
    while True:
        page = client.table("transfer_listings").select(
            "id,name,position,age,quality,potential,estimated_value,asking_price,deadline,url"
        ).gt("estimated_value", ETV_MIN).order("id").range(len(rows), len(rows) + 999).execute().data or []
        rows.extend(page)
        if len(page) < 1000:
            break
    out = []
    for r in rows:
        room = max_bid(float(r["estimated_value"])) - float(r.get("asking_price") or 0)
        if room < MIN_ROOM:
            continue
        # Deadline first, so the skip log below names only listings that end within the window.
        dl = parse_db_deadline(r.get("deadline"))
        if not (dl and after < dl <= until):
            continue
        if skip_young_low_potential(r.get("age"), r.get("potential")):
            logger.info("%s: skip, age %s with potential %s (under %d needs %s+).",
                        r.get("name"), r.get("age"), r.get("potential"), YOUNG_AGE, MIN_YOUNG_POTENTIAL)
            continue
        out.append({**r, "dl": dl, "room": room})
    return sorted(out, key=lambda r: (r["dl"], -r["room"]))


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


def load_negotiation(page, url: str, name: str) -> tuple[str, "BeautifulSoup"] | None:
    """Open a negotiation page, reloading it once when its figures are missing.

    Args:
        page: Playwright page.
        url: Negotiation page of the player.
        name: Player name, for the log.

    Returns:
        ``(body text, soup)``; ``None`` when the player is skipped (the reason is logged).
    """
    for attempt in (1, 2):
        response = page.goto(url)
        page.wait_for_load_state("domcontentloaded")
        if "comprar_jog_lista" not in page.url:
            logger.info("%s: skip, page moved to %s (already bid or no longer for sale).", name, page.url)
            return None
        text = page.inner_text("body")
        soup = BeautifulSoup(page.content(), "html.parser")
        if read_stat(soup, "Estimated Transfer Value") is not None:
            return text, soup
        # keep what the site sent instead, so the cause can be read from the run log
        logger.warning("%s: no figures on the page (try %d, HTTP %s, title %r, %d chars): %s", name, attempt,
                       response.status if response else "?", page.title(), len(text), " ".join(text.split())[:200])
        if attempt == 1:
            time.sleep(PAGE_RETRY_WAIT)
    logger.info("%s: skip, negotiation page did not show the Estimated Transfer Value.", name)
    return None


def notify_bids(lines: list[str]) -> None:
    """One Telegram message for the bids of this run. Never raises: a failed message must not fail the run."""
    if not lines or not (config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID):
        return
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
            data={"chat_id": config.TELEGRAM_CHAT_ID, "text": "\n".join(["Auto-bid:", *lines])}, timeout=10)
        if not response.ok:
            logger.warning("Telegram message not sent (HTTP %s).", response.status_code)
    except Exception as exc:  # the type only: the message of a requests error holds the URL, and so the token
        logger.warning("Telegram message not sent (%s).", type(exc).__name__)


def _listing_fields(row: dict, now: datetime) -> dict:
    """The columns that come from the ``transfer_listings`` row."""
    return {
        "player_id": str(row["id"]),
        "deadline": row["dl"].isoformat(),
        **{key: row.get(key) for key in ("name", "position", "age", "quality", "potential")},
        "captured_at": now.isoformat(),
    }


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


def save_bid_snapshots(records: list[dict]) -> None:
    """Keep the figures read just before each bid in ``listing_history``.

    Once we have bid, the negotiation page no longer opens, so the history job cannot read them. Never raises.
    """
    if not records:
        return
    try:
        table = SupabaseManager().client.table("listing_history")
    except Exception as exc:
        logger.warning("Bid figures not saved: %s", exc)
        return
    for record in records:
        try:
            table.upsert(record, on_conflict="player_id,deadline").execute()
        except Exception as exc:
            logger.warning("%s: bid figures not saved: %s", record.get("name"), exc)


def write_check_output(found: bool) -> None:
    """Write ``found=true|false`` for the workflow's later steps (``$GITHUB_OUTPUT``; nothing outside Actions)."""
    path = os.getenv("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"found={'true' if found else 'false'}\n")


def main(check: bool = False) -> None:
    """Scan candidates and bid (or print, in dry-run).

    Args:
        check: Only report whether there is any candidate (no browser), so the workflow can skip
            installing Playwright when there is nothing to bid on.
    """
    config.validate()
    live = os.getenv("AUTO_BID_LIVE", "").lower() == "true"
    now = datetime.now(timezone.utc)
    todo = candidates(now)
    mode = "LIVE" if live else "DRY-RUN"
    if check:
        mode = "CHECK"
    logger.info("%s mode: %d candidate(s) with room >= %s under the highest bid, deadline after %s up to %s UTC.",
                mode, len(todo), f"{MIN_ROOM:,}", *(f"{t:%H:%M}" for t in deadline_window(now)))
    if check:
        write_check_output(bool(todo))
        return
    if not todo:
        return

    ratios = load_sale_ratios()
    logger.info("Past sales, sale/average at %d%%: %s", RATIO_PERCENTILE * 100,
                ", ".join(f"{k} bids x{v:.2f}" for k, v in sorted(ratios.items())) or "none")
    scraper = BaseScraper(base_url=BASE_URL)
    scraper.start(headless=True)
    committed, placed = 0.0, 0
    told: list[str] = []
    figures: list[dict] = []
    try:
        scraper.login(config.PM_USERNAME, config.PM_PASSWORD)
        page = scraper.page
        page.on("dialog", lambda d: d.accept())
        for c in todo:
            name, url = c["name"], f"{BASE_URL}/comprar_jog_lista.asp?jg_id={c['id']}"
            try:
                wait = seconds_until_bid(c["dl"], datetime.now(timezone.utc))
                if wait > 0:
                    logger.info("%s: waiting %.0f s, until %d min before the deadline.", name, wait, LEAD_MINUTES)
                    time.sleep(wait)
                    scraper.login(config.PM_USERNAME, config.PM_PASSWORD)  # the session may have dropped meanwhile
                    page = scraper.page
                time.sleep(PAGE_DELAY)
                loaded = load_negotiation(page, url, name)
                if loaded is None:
                    continue
                text, soup = loaded
                read_at = datetime.now(timezone.utc)
                left = hours_left(text)
                if left is not None and left * 60 > MAX_LEFT_MINUTES:
                    logger.info("%s: skip, %.1f h left on the page.", name, left)
                    continue
                if left is None and c["dl"] <= datetime.now(timezone.utc):
                    logger.info("%s: skip, deadline passed.", name)
                    continue
                stat = lambda *labels: next((v for v in (read_stat(soup, lb) for lb in labels) if v is not None), None)  # noqa: E731
                asking_txt = stat("Asking Price for Bid")
                bids = int(clean_currency(stat("Bids") or "0"))
                bids_avg = clean_currency(stat("Bids Average (Scout)", "Average of the other clubs' bids (Scout)") or "0")
                bid, why = decide(
                    etv=clean_currency(stat("Estimated Transfer Value") or "0"),
                    asking=clean_currency(asking_txt) if asking_txt is not None else None,
                    bids=bids,
                    bids_avg=bids_avg,
                    funds=num_after(text, "Available Funds"),
                    committed=committed,
                    wages_sum=num_after(text, "Wages Sum"),
                    wage_roof=num_after(text, "Wage Roof of Club"),
                    min_wage=num_after(text, "Minimum Asked Wage"),
                    ratios=ratios,
                )
                if bid is None:
                    logger.info("%s: skip, %s.", name, why)
                    continue
                page.goto(f"{BASE_URL}/comparar_transf.asp?jog_id={c['id']}")
                page.wait_for_load_state("domcontentloaded")
                sales = recent_sales(page.inner_text("body"), datetime.now(GAME_TZ).date())
                if sales is None:
                    logger.info("%s: skip, could not read the Transfer Compare page.", name)
                    continue
                if len(sales) < MIN_SALES_365:
                    logger.info("%s: skip, only %d transfer(s) in the last 365 days (stale Estimated Transfer Value).",
                                name, len(sales))
                    continue
                if not live:
                    logger.info("%s: WOULD %s (room under the highest bid %s).", name, why, f"{c['room']:,.0f}")
                    continue
                page.goto(url)  # back to the negotiation page for the form
                page.wait_for_load_state("domcontentloaded")
                if "comprar_jog_lista" not in page.url or not page.query_selector("form input"):
                    logger.info("%s: skip, no bid form on the page.", name)
                    continue
                place_bid(page, bid)
                committed += bid
                placed += 1
                told.append(f"{name} {bid:,} ({bids} บิด เฉลี่ย {bids_avg:,.0f}) หมดเวลา "
                            f"{c['dl'].astimezone(OWNER_TZ):%H:%M}")
                logger.info("%s: BID PLACED, %s. Page now: %s | %s", name, why, page.url,
                            page.inner_text("body")[:200].replace("\n", " "))
                record = snapshot_record(c, soup, read_at)
                if record:
                    figures.append(record)
            except Exception as e:  # one bad page must not stop the rest
                logger.error("%s: failed: %s", name, e)
    finally:
        scraper.stop()
        save_bid_snapshots(figures)
        notify_bids(told)  # here too, so bids already placed are reported when the run fails later
    logger.info("Done: %d bid(s) placed, %s committed.", placed, f"{committed:,.0f}")


if __name__ == "__main__":
    main(check="--check" in sys.argv[1:])
