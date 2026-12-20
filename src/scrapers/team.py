"""
Team info scraper for PManager.org.

Extracts financial and squad statistics from the manager's own team
information page (``/info.asp``).
"""

import re
from typing import Any

from bs4 import BeautifulSoup

from src.core.logger import logger
from src.core.utils import clean_currency
from src.scrapers.base import BaseScraper


class TeamInfoScraper(BaseScraper):
    """Scrapes the manager's team information page."""

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _extract_value(self, soup: BeautifulSoup, label_text: str) -> str:
        """Extract the table-cell value that follows a label cell.

        Args:
            soup: Parsed HTML tree to search.
            label_text: Exact text content of the label cell to locate.

        Returns:
            Text content of the value cell, or ``"N/A"`` if not found.
        """
        element = soup.find(string=re.compile(re.escape(label_text)))
        if element:
            parent_td = element.find_parent("td")
            if parent_td:
                value_td = parent_td.find_next_sibling("td")
                if value_td:
                    return value_td.get_text(strip=True, separator=" ")
        return "N/A"

    @staticmethod
    def _redesigned_values(soup: BeautifulSoup) -> dict[str, str]:
        """Label -> value pairs from the redesigned ``info.asp`` (``inf-*`` classes).

        Covers the ``inf-fact`` and ``inf-cell`` key/value pairs, plus the team name
        (``h1.inf-hero__name``) and available funds (``.inf-money__v``), which have no label cell.
        """
        values: dict[str, str] = {}
        for box, key_cls, val_cls in (
            ("inf-fact", "inf-fact__k", "inf-fact__v"),
            ("inf-cell", "inf-cell__k", "inf-cell__v"),
        ):
            for node in soup.find_all(class_=box):
                k = node.find(class_=key_cls)
                v = node.find(class_=val_cls)
                if k and v:
                    values.setdefault(k.get_text(strip=True).lower(), v.get_text(" ", strip=True))
        name = soup.find("h1", class_="inf-hero__name")
        if name:
            values["name"] = name.get_text(strip=True)
        money = soup.find(class_="inf-money__v")
        if money:
            values["available funds"] = money.get_text(" ", strip=True)
        return values

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def get_team_info(self) -> dict[str, Any]:
        """Scrape all team information from ``/info.asp``.

        Returns:
            Dictionary containing raw string values for each field plus
            ``*_int`` float versions for numeric currency fields. Example keys:
            ``team_name``, ``available_funds``, ``available_funds_int``,
            ``wages_sum``, ``wages_sum_int``, ``players_count``, etc.
        """
        logger.info("Navigating to Team Info page...")
        self.page.goto(f"{self.base_url}/info.asp")
        self.page.wait_for_load_state("networkidle")

        try:
            self.page.wait_for_selector(".inf-fact, table.table_border", timeout=5000)
        except Exception as e:
            logger.debug("Timeout waiting for team info table: %s", e)

        content = self.page.content()
        soup = BeautifulSoup(content, "html.parser")

        info: dict[str, Any] = {}
        new = self._redesigned_values(soup)

        def _value(label: str) -> str:
            # Redesigned page first, then the old table layout.
            return new.get(label.lower()) or self._extract_value(soup, label)

        info["manager"] = _value("Manager")
        info["team_name"] = _value("Name")
        info["available_funds"] = _value("Available Funds")
        info["financial_situation"] = _value("Financial Situation")
        info["wage_average"] = _value("Wage Average")
        info["wages_sum"] = _value("Wages Sum")
        info["wage_roof"] = _value("Wage Roof of Club")
        info["academy"] = _value("Academy")
        info["players_count"] = _value("Players")
        info["age_average"] = _value("Age Average")
        info["players_value"] = _value("Players Value")
        info["team_reputation"] = _value("Team Reputation")
        info["current_division"] = _value("Current Division")
        info["fan_club_size"] = _value("Fan Club Size")

        # Parse numeric currency fields (strip any trailing "+X" bonus amounts)
        currency_fields = [
            "available_funds",
            "wages_sum",
            "wage_roof",
            "players_value",
            "wage_average",
        ]
        for key in currency_fields:
            if key in info and info[key] != "N/A":
                raw_val = info[key].split("+")[0].strip()
                info[f"{key}_int"] = clean_currency(raw_val)

        return info
