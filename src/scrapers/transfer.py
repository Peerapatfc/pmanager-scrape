"""
Transfer market scraper for PManager.org.

Provides :class:`TransferScraper` which walks the global transfer market,
collects player IDs, and extracts per-player financial and skill data.
"""

import os
import re
import threading
import time
from collections import deque
from datetime import date
from typing import Any

from bs4 import BeautifulSoup

from src import constants
from src.core.logger import logger
from src.core.utils import (
    clean_currency,
    game_now,
    parse_quality,
    parse_skill_flags,
    read_bids_avg,
    read_player_name,
    read_stat,
)
from src.scrapers.base import BaseScraper


def tier_rank(tier: str | None) -> int:
    """Index of ``tier`` in :data:`constants.TIERS`, or ``-1`` when missing or unknown."""
    name = (tier or "").strip()
    return constants.TIERS.index(name) if name in constants.TIERS else -1


def meets_scrape_criteria(quality: str | None, potential: str | None) -> bool:
    """True when quality is above Good, or potential is above Passable."""
    return (
        tier_rank(quality) > tier_rank(constants.SCRAPE_QUALITY_ABOVE)
        or tier_rank(potential) > tier_rank(constants.SCRAPE_POTENTIAL_ABOVE)
    )


class RateLimitError(RuntimeError):
    """The site kept answering HTTP 429 after every retry."""


class LoggedOutError(RuntimeError):
    """The site answered with its login form: the session has ended."""


#: Waits (seconds) between retries of an HTTP 429; a ``Retry-After`` header wins, capped below.
RATE_LIMIT_BACKOFF: tuple[float, ...] = (5.0, 15.0, 45.0)
RATE_LIMIT_MAX_WAIT: float = 120.0

#: Skills shown per player on the search page.
SKILL_COUNT: int = 12


#: Minimum seconds between two HTTP requests across all threads (``PM_REQUEST_DELAY`` overrides).
REQUEST_MIN_INTERVAL: float = float(os.getenv("PM_REQUEST_DELAY", "0.7"))

#: A 429 doubles the spacing, up to this many seconds; it halves again after a clean streak.
MAX_REQUEST_INTERVAL: float = 10.0
CLEAN_STREAK_TO_SPEED_UP: int = 20

#: "Blocked" = this share of the last RATE_WINDOW requests got a 429 (retries count as requests).
RATE_WINDOW: int = 30
BLOCKED_RATIO: float = 0.8


def _retry_after(resp: Any) -> float | None:
    """Seconds from a numeric ``Retry-After`` header, or ``None``."""
    try:
        return max(0.0, float(resp.headers.get("Retry-After")))
    except (TypeError, ValueError):
        return None


def parse_listed_players(soup: BeautifulSoup) -> dict[str, dict[str, Any]]:
    """Read age, the 12 skills, Quality and Potential of each player on a search results page.

    Returns:
        Player id -> the values under the same keys :meth:`TransferScraper.get_player_details` uses.
        Rows missing any of them are left out.
    """
    players: dict[str, dict[str, Any]] = {}
    for row in soup.select("tr.sq-row"):
        link = row.find("a", href=re.compile(r"jg_id=\d+"))
        age = row.select_one(".tlf-c-age")
        quality = row.select_one(".sq-qp .pm-qv")
        potential = row.select_one(".sq-qp .inf-grade:not(.pm-qv):not(.pm-av)")
        skills = {
            item["title"]: int(value.get_text(strip=True))
            for item in row.select(".sq-sks__i[title]")
            if (value := item.select_one(".sq-sk")) and value.get_text(strip=True).isdigit()
        }
        if not (link and age and quality and potential and len(skills) == SKILL_COUNT):
            continue
        player: dict[str, Any] = {"age": age.get_text(strip=True), **skills}
        player["Quality"], score = parse_quality(quality.get_text(" ", strip=True))
        if score is not None:
            player["quality_score"] = score
        player["Potential"] = potential.get_text(" ", strip=True)
        affected = row.select_one(".sq-qp .pm-av")
        if affected:
            player["Affected Quality"] = affected.get_text(" ", strip=True)
        players[re.search(r"jg_id=(\d+)", link["href"]).group(1)] = player
    return players


def parse_listed_market(soup: BeautifulSoup) -> dict[str, dict[str, Any]]:
    """Read asking price, deadline and number of bids of each player on a search results page.

    Returns:
        Player id -> ``asking_price``, ``deadline`` (``"D/M/YYYY at HH:MM"``) and ``bids_count``.
        Rows where any of them cannot be read are left out, so the price page is opened instead.
    """
    market: dict[str, dict[str, Any]] = {}
    for row in soup.select("tr.sq-row"):
        link = row.select_one("a.tlf-ico--buy[href*='jg_id=']")
        price = row.select_one(".tlf-dl2")  # sits in the Ask. Price cell, after the figure
        cell = row.select_one("td.tlf-c-dl")
        if not (link and price and cell):
            continue
        text = cell.get_text(" ", strip=True)
        if cell.select_one(".tlf-today") and re.fullmatch(r"\d{1,2}:\d{2}", text):
            now = game_now()
            deadline = f"{now.day}/{now.month}/{now.year} at {text}"
        elif match := re.fullmatch(r"(\d{1,2}/\d{1,2})/(\d{2}) (\d{1,2}:\d{2})", text):
            deadline = f"{match[1]}/20{match[2]} at {match[3]}"
        else:
            continue
        bids = link.find("b")
        if link.get("title") == "Without Bids":
            bids_count = "0"
        elif bids and bids.get_text(strip=True).isdigit():
            bids_count = bids.get_text(strip=True)
        else:
            continue
        market[re.search(r"jg_id=(\d+)", link["href"]).group(1)] = {
            "asking_price": int(clean_currency(str(price.parent.contents[0]))),
            "deadline": deadline,
            "bids_count": bids_count,
        }
    return market


def profile_unchanged(stored: dict[str, Any], listed: dict[str, Any]) -> bool:
    """True when a ``players`` row still matches the search page, so the profile page can be skipped.

    A row without ``skill_flags`` was never read from a profile page, so it does not count.
    """
    if stored.get("skill_flags") is None or str(stored.get("age")) != listed["age"]:
        return False
    skills = stored.get("skills") or {}
    return all(skills.get(name) == value for name, value in listed.items() if isinstance(value, int) and name != "quality_score")


class TransferScraper(BaseScraper):
    """Scrapes the PManager transfer market listing and individual player pages."""

    #: Default URL that searches for all listed players (no filters applied).
    SEARCH_URL_TEMPLATE: str = (
        "https://www.pmanager.org/procurar.asp?action=proc_jog&nome=&pos=0&nacional=-1&lado=-1"
        "&idd_op=%3C&idd=Any&temp_op=%3C&temp=Any&expe_op=%3E%3D&expe=Any&con_op=%3C&con=Any"
        "&pro_op=%3E&pro=Any&vel_op=%3E&vel=Any&forma_op=%3E&forma=Any&cab_op=%3E&cab=Any"
        "&ord_op=%3C%3D&ord=Any&cul_op=%3E&cul=Any&pre_op=%3E&pre=Any&forca_op=%3E&forca=Any"
        "&lesionado=Any&prog_op=%3E&prog=Any&tack_op=%3E&tack=Any&internacional=Any&passe_op=%3E&passe=Any"
        "&pais=-1&rem_op=%3E&rem=Any&tec_op=%3E&tec=Any&jmaos_op=%3E&jmaos=Any&saidas_op=%3E&saidas=Any"
        "&reflexos_op=%3E&reflexos=Any&agilidade_op=%3E&agilidade=Any&B1=Pesquisar&field=&pid=1"
        "&sort=0&pv=1&qual_op=%3E&qual=Any&talento=Any"
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.base_interval: float = REQUEST_MIN_INTERVAL
        self.min_interval: float = REQUEST_MIN_INTERVAL
        self._throttle_lock = threading.Lock()
        self._next_request_at = 0.0
        self._recent: deque[bool] = deque(maxlen=RATE_WINDOW)  # True = that request got a 429
        self._clean_streak = 0
        self.listed: dict[str, dict[str, Any]] = {}  # what the search pages showed, by player id
        self.listed_market: dict[str, dict[str, Any]] = {}  # their price, deadline and bids, same source

    def _note_response(self, rate_limited: bool) -> None:
        """Slow the request spacing down after a 429 and speed it up after a clean streak."""
        with self._throttle_lock:
            self._recent.append(rate_limited)
            if rate_limited:
                self._clean_streak = 0
                self.min_interval = min(max(self.min_interval * 2, self.base_interval), MAX_REQUEST_INTERVAL)
            else:
                self._clean_streak += 1
                if self._clean_streak >= CLEAN_STREAK_TO_SPEED_UP and self.min_interval > self.base_interval:
                    self._clean_streak = 0
                    self.min_interval = max(self.min_interval / 2, self.base_interval)

    def is_blocked(self) -> bool:
        """True when almost every recent request was answered with HTTP 429."""
        with self._throttle_lock:
            return len(self._recent) == self._recent.maxlen and sum(self._recent) >= BLOCKED_RATIO * len(self._recent)

    def _throttle(self) -> None:
        """Space HTTP requests at least ``min_interval`` apart, whichever thread sends them."""
        if self.min_interval <= 0:
            return
        with self._throttle_lock:
            now = time.monotonic()
            start = max(now, self._next_request_at)
            self._next_request_at = start + self.min_interval
        if start > now:
            time.sleep(start - now)

    @classmethod
    def criteria_search_urls(cls) -> list[str]:
        """Two market searches whose union is "quality above Good OR potential above Passable".

        The site can only AND filters, so the OR is two searches. Their ``qual`` / ``prog``
        values are the tier position + 1 (1-10), with the ``>`` operator already in the template.
        """
        qual = constants.TIERS.index(constants.SCRAPE_QUALITY_ABOVE) + 1
        prog = constants.TIERS.index(constants.SCRAPE_POTENTIAL_ABOVE) + 1
        base = cls.SEARCH_URL_TEMPLATE
        assert "&qual=Any&" in base + "&" and "&prog=Any&" in base
        return [base.replace("&qual=Any", f"&qual={qual}", 1), base.replace("&prog=Any", f"&prog={prog}", 1)]

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_val(self, soup: BeautifulSoup, label: str, is_curr: bool = True) -> Any:
        """Extract a table-cell value that follows a label cell.

        Searches ``soup`` for a text node matching ``label``, then returns the
        content of the immediately following ``<td>``.

        Args:
            soup: Parsed HTML tree to search.
            label: Regex-compatible label string to locate.
            is_curr: When ``True`` (default) the value is parsed as a currency
                float via :func:`~src.core.utils.clean_currency`.

        Returns:
            Parsed float if ``is_curr`` is ``True``, raw string otherwise, or
            ``None`` if the label or sibling cell is not found.
        """
        stat = read_stat(soup, label)
        if stat is not None:
            return clean_currency(stat) if is_curr else stat
        node = soup.find(string=re.compile(label))
        if node:
            parent = node.find_parent("td")
            if parent:
                val_td = parent.find_next_sibling("td")
                if val_td:
                    txt = val_td.get_text(strip=True)
                    return clean_currency(txt) if is_curr else txt
        return None

    def _fetch_html(self, url: str, selector: str = "body") -> str:
        """Return a page's HTML over the HTTP session if enabled, else via the browser.

        Raises:
            LoggedOutError: When the site answers with its login form.
            RuntimeError: When the HTTP response is not a 200 page.
        """
        if self.http is not None:
            for attempt in range(len(RATE_LIMIT_BACKOFF) + 1):
                self._throttle()
                resp = self.http.get(url, timeout=30)
                self._note_response(resp.status_code == 429)
                if resp.status_code != 429:
                    break
                if attempt == len(RATE_LIMIT_BACKOFF):
                    raise RateLimitError(f"HTTP 429 after {attempt} retries for {url}")
                # The site's Retry-After is often just 1s, which is too short to clear its limit:
                # never wait less than our own backoff step.
                wait = max(_retry_after(resp) or 0.0, RATE_LIMIT_BACKOFF[attempt])
                wait = min(wait, RATE_LIMIT_MAX_WAIT)
                logger.warning(
                    "HTTP 429, retry %d in %.0fs (request spacing now %.1fs): %s",
                    attempt + 1, wait, self.min_interval, url,
                )
                time.sleep(wait)
            if resp.status_code != 200:
                raise RuntimeError(f"HTTP {resp.status_code} for {url}")
            if 'id="utilizador"' in resp.text:
                raise LoggedOutError(f"Logged out at {url}")
            return resp.text
        self.page.goto(url, wait_until="domcontentloaded")
        try:
            self.page.wait_for_selector(selector, timeout=3000)
        except Exception as e:
            logger.debug("Timeout waiting for %s on %s: %s", selector, url, e)
        return self.page.content()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def search_transfer_list(
        self, search_url: str | None = None, max_pages: int = 150
    ) -> list[str]:
        """Collect all player IDs from the transfer market listing pages.

        Args:
            search_url: Custom search URL. Falls back to the full-market
                :attr:`SEARCH_URL_TEMPLATE` when omitted.
            max_pages: Upper bound on the number of result pages to traverse.

        Returns:
            Deduplicated list of player ID strings found across all pages.
        """
        if search_url:
            logger.info("Navigating to Custom Search: %s", search_url)
            current_url = search_url
        else:
            logger.info("Navigating to ALL players search...")
            current_url = self.SEARCH_URL_TEMPLATE

        page_num = 1
        all_players: list[str] = []

        while page_num <= max_pages:
            logger.info("Scraping page %d...", page_num)
            soup = BeautifulSoup(self._fetch_html(current_url), "html.parser")

            self.listed.update(parse_listed_players(soup))
            self.listed_market.update(parse_listed_market(soup))

            links = soup.find_all("a", href=re.compile(r"comprar_jog_lista\.asp\?jg_id="))
            page_players: list[str] = []
            for link in links:
                try:
                    href = link["href"]
                    # Use [-1] to safely handle any extra query params after jg_id=
                    player_id = href.split("jg_id=")[-1]
                    page_players.append(player_id)
                except (KeyError, IndexError):
                    continue

            unique_on_page = list(set(page_players))
            logger.info("  Found %d players on page %d.", len(unique_on_page), page_num)
            all_players.extend(unique_on_page)

            next_page_pid = page_num + 1
            next_link = soup.find("a", href=re.compile(f"&pid={next_page_pid}"))

            if next_link:
                href = next_link["href"]
                current_url = href if href.startswith("http") else f"{self.base_url}/{href}"
                page_num += 1
            else:
                logger.info("No next page found. Stopping.")
                break

        unique_players = list(set(all_players))
        logger.info("Total unique players found: %d", len(unique_players))
        return unique_players

    def _read_price_page(self, player_id: str) -> dict[str, Any]:
        """Estimated value, asking price, deadline and bids from the negotiation page."""
        data: dict[str, Any] = {}
        neg_url = f"{self.base_url}/comprar_jog_lista.asp?jg_id={player_id}"
        soup_neg = BeautifulSoup(self._fetch_html(neg_url), "html.parser")

        data["estimated_value"] = 0
        data["asking_price"] = 0
        data["deadline"] = "N/A"
        data["bids_count"] = "0"
        data["bids_avg"] = "0"

        try:
            data["estimated_value"] = self._get_val(soup_neg, "Estimated Transfer Value") or 0
            data["asking_price"] = self._get_val(soup_neg, "Asking Price for Bid") or 0

            clock = soup_neg.find(class_="cj-clock__at")
            deadline_node = None if clock else soup_neg.find(string="Deadline")
            if clock:
                data["deadline"] = clock.get_text(strip=True, separator=" ")
            if deadline_node:
                deadline_parent = deadline_node.find_parent("td")
                if deadline_parent:
                    deadline_td = deadline_parent.find_next_sibling("td")
                    if deadline_td:
                        data["deadline"] = deadline_td.get_text(strip=True, separator=" ")

            bids_stat = read_stat(soup_neg, "Bids")
            bids_avg_stat = read_bids_avg(soup_neg)
            if bids_stat is not None:
                data["bids_count"] = bids_stat
            if bids_avg_stat is not None:
                data["bids_avg"] = bids_avg_stat
            bids_node = None if bids_stat is not None else soup_neg.find(string="Bids")
            if bids_node:
                bids_parent = bids_node.find_parent("td")
                if bids_parent:
                    bids_td = bids_parent.find_next_sibling("td")
                    if bids_td:
                        data["bids_count"] = bids_td.get_text(strip=True)

            bids_avg_node = None if bids_avg_stat is not None else soup_neg.find(string="Bids Average (Scout)")
            if bids_avg_node:
                bids_avg_parent = bids_avg_node.find_parent("td")
                if bids_avg_parent:
                    bids_avg_td = bids_avg_parent.find_next_sibling("td")
                    if bids_avg_td:
                        data["bids_avg"] = bids_avg_td.get_text(strip=True)

        except Exception as e:
            logger.error("Error scraping financials for %s: %s", player_id, e, exc_info=True)

        return data

    def reuses_price(self, player_id: str, stored: dict[str, Any] | None, estimate: dict[str, Any] | None) -> bool:
        """True when the price page can be skipped.

        That takes a player who has not changed since the last run, the Estimated Transfer Value
        read then, and no bids: the average bid is only shown on the price page.
        """
        listed = self.listed.get(player_id)
        market = self.listed_market.get(player_id)
        return bool(
            stored and listed and market and estimate and estimate.get("estimated_value")
            and market["bids_count"] == "0"
            and estimate.get("quality") == listed["Quality"]
            and profile_unchanged(stored, listed)
        )

    def get_player_details(
        self, player_id: str, stored: dict[str, Any] | None = None, estimate: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Scrape comprehensive data for a single player.

        Visits two pages per player:
        1. The negotiation page (``comprar_jog_lista.asp``) for financials. Skipped when
           :meth:`reuses_price` says the search page and the last run already hold them.
        2. The profile page (``ver_jogador.asp``) for skills and attributes. Skipped when
           ``stored`` has the same age and skills as the search page showed.

        Args:
            player_id: Numeric player ID string from PManager.
            stored: The player's ``players`` row, if there is one.
            estimate: The player's ``transfer_listings`` row from the last run, if there is one.

        Returns:
            Dictionary with keys: ``id``, ``url``, ``estimated_value``,
            ``asking_price``, ``deadline``, ``bids_count``, ``bids_avg``,
            ``name``, ``position``, ``age``, ``nationality``, plus any skill
            names scraped from the profile page.
        """
        data: dict[str, Any] = {
            "id": player_id,
            "url": f"{self.base_url}/ver_jogador.asp?jog_id={player_id}",
        }

        if self.reuses_price(player_id, stored, estimate):
            data.update(estimated_value=estimate["estimated_value"], bids_avg="0", **self.listed_market[player_id])
        else:
            data.update(self._read_price_page(player_id))

        listed = self.listed.get(player_id)
        if stored and listed and profile_unchanged(stored, listed):
            kept = {key: stored.get(key) for key in ("name", "position", "nationality", "skill_flags")}
            return {**(stored.get("skills") or {}), **data, **kept, **listed}

        # --- PART 2: Skills (Profile Page) ---
        profile_url = data["url"]
        soup = BeautifulSoup(self._fetch_html(profile_url, "div#infos"), "html.parser")

        def get_general_info(label: str) -> str:
            b_tag = soup.find("b", string=label)
            if b_tag:
                parent = b_tag.find_parent("td")
                if parent:
                    value_td = parent.find_next_sibling("td", class_="team_players")
                    if value_td:
                        return value_td.get_text(strip=True)
                    next_td = parent.find_next_sibling("td")
                    if next_td and not next_td.get_text(strip=True):
                        value_td = next_td.find_next_sibling("td")
                        if value_td:
                            return value_td.get_text(strip=True)
            return "N/A"

        data["name"] = read_player_name(soup) or "N/A"
        data["position"] = get_general_info("Position")
        data["age"] = get_general_info("Age").replace("Years", "").strip()
        data["nationality"] = get_general_info("Nationality")

        potential_skill_rows = soup.find_all("td", class_=["list1", "list2"])
        for td in potential_skill_rows:
            b_tag = td.find("b")
            if b_tag:
                skill_name = b_tag.get_text(strip=True)
                siblings = td.find_next_siblings("td")
                skill_value = None

                for sib in siblings:
                    text = sib.get_text(strip=True)
                    if text.isdigit():
                        skill_value = int(text)
                        break
                    if not skill_value and text and ("Fit" in text or "%" in text):
                        skill_value = text
                        break

                if skill_value is not None:
                    data[skill_name] = skill_value
                elif "Fitness" in skill_name and siblings:
                    data[skill_name] = siblings[0].get_text(strip=True)

        data["skill_flags"] = parse_skill_flags(soup)

        for label in ["Quality", "Potential", "Affected Quality"]:
            if label not in data:
                b_tag = soup.find("b", string=label)
                if b_tag:
                    parent = b_tag.find_parent("td")
                    if parent:
                        for sib in parent.find_next_siblings("td"):
                            txt = sib.get_text(" ", strip=True)
                            if txt:
                                if label == "Quality":
                                    data[label], score = parse_quality(txt)
                                    if score is not None:
                                        data["quality_score"] = score
                                else:
                                    data[label] = txt
                                break

        return data

    def get_player_history(self, player_id: str, days: list[date]) -> float:
        """Scrape the price of a transfer made on one of ``days`` from the player's history page.

        Args:
            player_id: Numeric player ID string from PManager.
            days: Dates the sale can carry, most likely first. A transfer on any other
                day belongs to a different listing.

        Returns:
            Transfer price as a float, or ``0.0`` if there is none on those days.
        """
        history_url = f"{self.base_url}/marcos_jog.asp?jog_id={player_id}"
        logger.debug("Checking history for %s...", player_id)

        try:
            self.page.goto(history_url)
            try:
                self.page.wait_for_selector("div#tabela_titulo", timeout=3000)
            except Exception as e:
                logger.debug("Timeout waiting for history page (%s): %s", player_id, e)

            soup = BeautifulSoup(self.page.content(), "html.parser")

            transfers_header = None
            for div in soup.find_all("div", id="tabela_titulo"):
                if "Transfers" in div.get_text(strip=True):
                    transfers_header = div
                    break

            if transfers_header:
                # never transferred: there is no table, so find_next would reach another section's
                if any(
                    "no records yet" in n.get_text()
                    for n in transfers_header.find_next_siblings("center", limit=1)
                ):
                    return 0.0
                transfers_table = transfers_header.find_next("table", class_="table_border")
                if transfers_table:
                    rows = transfers_table.find_all("tr", class_=["list1", "list2"])
                    cells = [[c.get_text(strip=True) for c in row.find_all("td")] for row in rows]
                    for day in days:
                        for cols in cells:
                            if len(cols) >= 4 and cols[0] == day.strftime("%d/%m/%Y"):
                                return clean_currency(cols[3])

        except Exception as e:
            logger.error("Error scraping history for %s: %s", player_id, e, exc_info=True)

        return 0.0

    def get_bid_info(self, player_id: str) -> dict[str, Any]:
        """Quickly fetch current bid and listing data for a player.

        Args:
            player_id: Numeric player ID string from PManager.

        Returns:
            Dictionary with keys: ``estimated_value``, ``bids_count``,
            ``bids_avg``, ``deadline``.
        """
        neg_url = f"{self.base_url}/comprar_jog_lista.asp?jg_id={player_id}"
        data: dict[str, Any] = {
            "estimated_value": 0,
            "bids_count": 0,
            "bids_avg": "0",
            "deadline": "N/A",
        }

        try:
            self.page.goto(neg_url)
            try:
                self.page.wait_for_selector("body", timeout=3000)
            except Exception as e:
                logger.debug("Timeout waiting for bid page (%s): %s", player_id, e)

            soup = BeautifulSoup(self.page.content(), "html.parser")

            data["estimated_value"] = self._get_val(soup, "Estimated Transfer Value") or 0

            clock = soup.find(class_="cj-clock__at")
            if clock:
                data["deadline"] = clock.get_text(strip=True, separator=" ")
            dl = None if clock else soup.find(string="Deadline")
            if dl:
                parent = dl.find_parent("td")
                if parent:
                    val_td = parent.find_next_sibling("td")
                    if val_td:
                        data["deadline"] = val_td.get_text(strip=True, separator=" ")

            bids_stat = read_stat(soup, "Bids")
            if bids_stat is not None and bids_stat.isdigit():
                data["bids_count"] = int(bids_stat)
            bavg_stat = read_bids_avg(soup)
            if bavg_stat is not None:
                data["bids_avg"] = bavg_stat
            bids = None if bids_stat is not None else soup.find(string="Bids")
            if bids:
                parent = bids.find_parent("td")
                if parent:
                    val_td = parent.find_next_sibling("td")
                    if val_td:
                        txt = val_td.get_text(strip=True)
                        if txt.isdigit():
                            data["bids_count"] = int(txt)

            bavg = None if bavg_stat is not None else soup.find(string="Bids Average (Scout)")
            if bavg:
                parent = bavg.find_parent("td")
                if parent:
                    val_td = parent.find_next_sibling("td")
                    if val_td:
                        data["bids_avg"] = val_td.get_text(strip=True)

        except Exception as e:
            logger.error("Error scraping bid info for %s: %s", player_id, e, exc_info=True)

        return data
