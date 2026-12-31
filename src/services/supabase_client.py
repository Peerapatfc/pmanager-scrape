"""
Supabase database client for pmanager-scrape.

Provides :class:`SupabaseManager` which wraps all database operations
(upserts, reads, deletes) for the six project tables: ``players``,
``transfer_listings``, ``bot_opportunities``, ``team_info``,
``upcoming_fixtures``, and ``fixture_analysis``.

All write methods coerce NumPy / Pandas types to native Python before
sending to Supabase, since the client library rejects ``np.int64`` etc.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

from supabase import create_client

from src import constants
from src.config import config
from src.core.logger import logger
from src.core.utils import game_now
from src.services.skill_history import build_skill_history_rows


class SupabaseManager:
    """High-level interface for all Supabase database operations."""

    def __init__(self) -> None:
        self.client = create_client(config.SUPABASE_URL, config.SUPABASE_KEY)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _to_native(val: Any) -> Any:
        """Convert NumPy / Pandas scalar types to native Python equivalents.

        The Supabase Python client serialises values with ``json.dumps`` which
        cannot handle ``np.int64``, ``np.float64``, etc. This helper converts
        any such value to its native Python counterpart.

        Args:
            val: Any value, potentially a NumPy scalar.

        Returns:
            A JSON-serialisable native Python value.
        """
        # Handle Python-native float NaN/inf (produced by pandas .to_dict())
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
            return None

        try:
            import numpy as np  # optional dependency — only used if pandas is installed

            if isinstance(val, np.ndarray):
                return val.tolist()
            if isinstance(val, np.integer):
                return int(val)
            if isinstance(val, np.floating):
                v = float(val)
                return None if (np.isnan(v) or np.isinf(v)) else v
            if isinstance(val, np.bool_):
                return bool(val)
        except ImportError:
            pass

        return val

    def _coerce_record(
        self,
        row: dict[str, Any],
        int_cols: tuple[str, ...] = (),
        float_cols: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Apply standard type coercions to a database row dict.

        Converts integer columns from string/float to ``int`` and float
        columns from string to ``float``, handling empty strings and
        ``ValueError`` / ``TypeError`` gracefully.

        Args:
            row: Mutable dict of column → value pairs (modified in place).
            int_cols: Column names that should be coerced to ``int``.
            float_cols: Column names that should be coerced to ``float``.

        Returns:
            The same ``row`` dict after coercions have been applied.
        """
        if "age" in row:
            try:
                row["age"] = int(row["age"]) if row["age"] else None
            except (ValueError, TypeError):
                row["age"] = None

        for col in int_cols:
            if col in row:
                try:
                    row[col] = int(row[col]) if row[col] != "" else 0
                except (ValueError, TypeError):
                    row[col] = 0

        for col in float_cols:
            if col in row:
                try:
                    row[col] = float(row[col]) if row[col] != "" else 0.0
                except (ValueError, TypeError):
                    row[col] = 0.0

        return row

    def _upsert_batched(self, table: str, rows: list[dict[str, Any]]) -> None:
        """Upsert rows into a Supabase table in safe batch sizes.

        Args:
            table: Target table name.
            rows: List of row dicts to upsert.
        """
        batch_size = constants.DEFAULT_BATCH_SIZE
        for i in range(0, len(rows), batch_size):
            batch = rows[i : i + batch_size]
            try:
                self.client.table(table).upsert(batch).execute()
            except Exception as e:
                logger.error(
                    "Failed to upsert %s batch starting at row %d: %s", table, i, e
                )

    # ------------------------------------------------------------------
    # players table
    # ------------------------------------------------------------------

    def upsert_players(self, records: list[dict[str, Any]]) -> None:
        """Batch upsert player records into the ``players`` table.

        Known schema columns are mapped to their DB column names; all other
        keys are packed into the ``skills`` JSONB column.

        Args:
            records: List of raw player dicts from the scraper.
        """
        KNOWN_COLS = {
            "id", "name", "position", "age", "nationality",
            "Quality", "Potential", "Affected Quality",
            "bids_count", "bids_avg", "deadline", "url",
            "last_transfer_price", "sale_to_bid_ratio", "skill_flags",
        }
        KNOWN_DB_COLS = {
            "id", "name", "position", "age", "nationality",
            "quality", "potential", "affected_quality",
            "bids_count", "bids_avg", "deadline", "url",
            "last_transfer_price", "sale_to_bid_ratio", "skill_flags",
        }

        rows: list[dict[str, Any]] = []
        for rec in records:
            row: dict[str, Any] = {}
            skills: dict[str, Any] = {}

            for key, val in rec.items():
                if key == "quality_score":
                    continue  # only transfer_listings has this column; keep it out of the skills JSONB
                db_key = key.lower().replace(" ", "_")
                if key in KNOWN_COLS or db_key in KNOWN_DB_COLS:
                    row[db_key] = self._to_native(val)
                else:
                    skills[key] = self._to_native(val)

            row["skills"] = skills

            if "id" not in row or not row["id"]:
                continue

            # ponytail: skip unscouted players — all numeric skills zero means PManager showed "?"
            numeric_vals = [v for v in skills.values() if isinstance(v, (int, float))]
            if numeric_vals and all(v == 0 for v in numeric_vals):
                logger.debug("Skipping player %s: all skills zero (unscouted)", row.get("id"))
                continue

            row["id"] = str(row["id"])
            self._coerce_record(row)
            rows.append(row)

        if not rows:
            return

        self._upsert_batched("players", rows)
        logger.info("Upserted %d rows to 'players'", len(rows))

    def delete_zero_skill_players(self) -> int:
        """Remove players whose numeric skills are all zero (unscouted)."""
        resp = self.client.table("players").select("id, skills").execute()
        all_players = resp.data or []

        to_delete = []
        for p in all_players:
            skills = p.get("skills") or {}
            nums = [v for v in skills.values() if isinstance(v, (int, float))]
            if not nums or all(v == 0 for v in nums):
                to_delete.append(p["id"])

        if not to_delete:
            logger.info("No zero-skill players to clean up.")
            return 0

        for i in range(0, len(to_delete), 500):
            batch = to_delete[i : i + 500]
            self.client.table("players").delete().in_("id", batch).execute()

        logger.info("Deleted %d zero-skill players.", len(to_delete))
        return len(to_delete)

    def get_stored_profiles(self, player_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Profile columns of the given players, by id. Empty on error, so every profile is read again."""
        try:
            rows: list[dict[str, Any]] = []
            for i in range(0, len(player_ids), 500):
                rows += (
                    self.client.table("players")
                    .select("id,name,position,age,nationality,skills,skill_flags")
                    .in_("id", player_ids[i : i + 500]).execute().data or []
                )
            return {r["id"]: r for r in rows}
        except Exception as e:
            logger.error("Failed to fetch stored profiles: %s", e)
            return {}

    def get_stored_estimates(self, player_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Estimated value and Quality from the last run, by id. Empty on error, so every price page is read."""
        try:
            rows: list[dict[str, Any]] = []
            for i in range(0, len(player_ids), 500):
                rows += (
                    self.client.table("transfer_listings")
                    .select("id,estimated_value,quality")
                    .in_("id", player_ids[i : i + 500]).execute().data or []
                )
            return {r["id"]: r for r in rows}
        except Exception as e:
            logger.error("Failed to fetch stored estimates: %s", e)
            return {}

    def get_all_players(self) -> list[dict[str, Any]]:
        """Fetch all player records from the ``players`` table.

        Paginates in batches of 1000 to bypass PostgREST's default row limit.

        Returns:
            List of player row dicts, or an empty list on error.
        """
        try:
            all_rows: list[dict[str, Any]] = []
            batch_size = 1000
            offset = 0
            while True:
                resp = (
                    self.client.table("players")
                    .select("*")
                    .range(offset, offset + batch_size - 1)
                    .execute()
                )
                batch = resp.data or []
                all_rows.extend(batch)
                if len(batch) < batch_size:
                    break
                offset += batch_size
            return all_rows
        except Exception as e:
            logger.error("Failed to fetch players: %s", e)
            return []

    @staticmethod
    def _all_rows(query) -> list[dict[str, Any]]:
        """Every row of ``query``: one request returns at most 1000."""
        rows: list[dict[str, Any]] = []
        while True:
            batch = query().order("id").range(len(rows), len(rows) + 999).execute().data or []
            rows += batch
            if len(batch) < 1000:
                return rows

    def get_players_for_price_update(self, lookback_days: int = 7) -> list[dict[str, Any]]:
        """Fetch only players relevant to the price updater.

        Returns active listings (future deadline) plus recently-completed
        listings (deadline within the past ``lookback_days`` days) that still
        have no recorded sale price.  This avoids iterating over the full
        historical player table.

        Args:
            lookback_days: How many days back to look for completed listings.

        Returns:
            List of matching player row dicts, or an empty list on error.
        """
        try:
            # deadlines are "YYYY-MM-DD HH:MM:SS" text on the game clock, compared as text
            now = game_now()
            stamp = now.strftime("%Y-%m-%d %H:%M:%S")
            cutoff = (now - timedelta(days=lookback_days)).strftime("%Y-%m-%d %H:%M:%S")

            # Active listings: deadline in the future
            active = self._all_rows(
                lambda: self.client.table("players").select("*").gt("deadline", stamp)
            )

            # Completed listings within lookback window that still need a price
            completed = self._all_rows(
                lambda: self.client.table("players")
                .select("*")
                .gte("deadline", cutoff)
                .lte("deadline", stamp)
                .or_("last_transfer_price.is.null,last_transfer_price.eq.0")
            )

            rows = {r["id"]: r for r in active + completed}
            logger.info(
                "Price updater scope: %d active + %d completed = %d unique players",
                len(active),
                len(completed),
                len(rows),
            )
            return list(rows.values())
        except Exception as e:
            logger.error("Failed to fetch players for price update: %s", e)
            return []

    def update_player(self, player_id: str, data: dict[str, Any]) -> None:
        """Update specific fields on a single player row.

        Args:
            player_id: Supabase row ID of the player.
            data: Dict of column → new value pairs.
        """
        clean = {k: self._to_native(v) for k, v in data.items()}
        try:
            self.client.table("players").update(clean).eq("id", str(player_id)).execute()
        except Exception as e:
            logger.error("Failed to update player %s: %s", player_id, e)

    # ------------------------------------------------------------------
    # transfer_listings table
    # ------------------------------------------------------------------

    def sync_transfer_listings(self, records: list[dict[str, Any]], listed_ids: set[str]) -> None:
        """Upsert the scraped listings, then delete the ones that ended or left the market.

        Args:
            records: List of transfer listing dicts from the scraper.
            listed_ids: Every player still on the market and within the scrape criteria,
                including those whose page could not be read (their old row is kept).
        """
        COL_MAP = {
            "id": "id",
            "name": "name",
            "position": "position",
            "age": "age",
            "Quality": "quality",
            "quality_score": "quality_score",
            "Potential": "potential",
            "estimated_value": "estimated_value",
            "asking_price": "asking_price",
            "value_diff": "value_diff",
            "roi": "roi",
            "forecast_sell": "forecast_sell",
            "forecast_profit": "forecast_profit",
            "deadline": "deadline",
            "url": "url",
            "last_updated": "last_updated",
        }

        rows: list[dict[str, Any]] = []
        for rec in records:
            row: dict[str, Any] = {}
            for src_key, db_key in COL_MAP.items():
                if src_key in rec:
                    row[db_key] = self._to_native(rec[src_key])

            if "id" not in row or not row["id"]:
                continue
            row["id"] = str(row["id"])

            self._coerce_record(
                row,
                int_cols=("estimated_value", "asking_price", "value_diff"),
                float_cols=("roi", "forecast_sell", "forecast_profit"),
            )
            # pandas turns a column with gaps into floats (78.0), which an INT column rejects; keep None for "no score".
            score = row.get("quality_score")
            row["quality_score"] = int(score) if score is not None else None
            rows.append(row)

        if not rows:
            return

        self._upsert_batched("transfer_listings", rows)
        logger.info("Upserted %d rows to 'transfer_listings'", len(rows))

        try:
            # Deadlines are stored on the game's clock.
            now = game_now().strftime("%Y-%m-%d %H:%M:%S")
            self.client.table("transfer_listings").delete().lt("deadline", now).execute()

            stored: list[str] = []
            while True:
                batch = (
                    self.client.table("transfer_listings").select("id").order("id")
                    .range(len(stored), len(stored) + 999).execute().data or []
                )
                stored += [r["id"] for r in batch]
                if len(batch) < 1000:
                    break
            gone = [pid for pid in stored if pid not in listed_ids]
            for i in range(0, len(gone), 500):
                self.client.table("transfer_listings").delete().in_("id", gone[i : i + 500]).execute()
            logger.info("Deleted ended listings and %d no longer on the market.", len(gone))
        except Exception as e:
            logger.error("Failed to clean up transfer_listings: %s", e)

    def get_all_transfer_listings(self) -> list[dict[str, Any]]:
        """Fetch all transfer listing records.

        Returns:
            List of transfer listing row dicts, or an empty list on error.
        """
        try:
            resp = self.client.table("transfer_listings").select("*").execute()
            return resp.data or []
        except Exception as e:
            logger.error("Failed to fetch transfer_listings: %s", e)
            return []

    # ------------------------------------------------------------------
    # bot_opportunities table
    # ------------------------------------------------------------------

    def upsert_bot_opportunities(self, records: list[dict[str, Any]]) -> None:
        """Batch upsert BOT opportunity records.

        Args:
            records: List of opportunity dicts from the scraper.
        """
        COL_MAP = {
            "id": "id",
            "name": "name",
            "position": "position",
            "age": "age",
            "quality": "quality",
            "team_name": "team_name",
            "estimated_value": "estimated_value",
            "asking_price": "asking_price",
            "value_diff": "value_diff",
            "profit_margin": "profit_margin",
            "url": "url",
            "last_evaluated_at": "last_evaluated_at",
        }

        rows: list[dict[str, Any]] = []
        for rec in records:
            row: dict[str, Any] = {}
            for src_key, db_key in COL_MAP.items():
                if src_key in rec:
                    row[db_key] = self._to_native(rec[src_key])

            if "id" not in row or not row["id"]:
                continue
            row["id"] = str(row["id"])

            self._coerce_record(
                row,
                int_cols=("estimated_value", "asking_price", "value_diff"),
                float_cols=("profit_margin",),
            )
            rows.append(row)

        if not rows:
            return

        self._upsert_batched("bot_opportunities", rows)
        logger.info("Upserted %d rows to 'bot_opportunities'", len(rows))

    def get_all_bot_opportunities(self) -> list[dict[str, Any]]:
        """Fetch all BOT opportunity records.

        Returns:
            List of opportunity row dicts, or an empty list on error.
        """
        try:
            resp = self.client.table("bot_opportunities").select("*").execute()
            return resp.data or []
        except Exception as e:
            logger.error("Failed to fetch bot_opportunities: %s", e)
            return []

    def get_batch_for_evaluation(
        self, batch_size: int = constants.DEFAULT_BATCH_SIZE
    ) -> list[dict[str, Any]]:
        """Fetch the oldest-evaluated BOT players for the next evaluation run.

        Args:
            batch_size: Maximum number of rows to return.

        Returns:
            List of opportunity row dicts ordered by ``last_evaluated_at``
            ascending (nulls first), or an empty list on error.
        """
        try:
            resp = (
                self.client.table("bot_opportunities")
                .select("*")
                .order("last_evaluated_at", desc=False, nullsfirst=True)
                .limit(batch_size)
                .execute()
            )
            return resp.data or []
        except Exception as e:
            logger.error("Failed to fetch bot evaluation batch: %s", e)
            return []

    def clear_bot_opportunities(self) -> None:
        """Delete all rows from the ``bot_opportunities`` table.

        Uses ``neq("id", "0")`` as a filter that matches every real row since
        no player ID will ever be the string ``"0"``.
        """
        try:
            self.client.table("bot_opportunities").delete().neq("id", "0").execute()
            logger.info("Cleared all records from 'bot_opportunities'")
        except Exception as e:
            logger.error("Failed to clear bot_opportunities: %s", e)

    # ------------------------------------------------------------------
    # team_info table
    # ------------------------------------------------------------------

    def upsert_team_info(self, info: dict[str, Any]) -> None:
        """Upsert the single team info row (always ``id=1``).

        Args:
            info: Dict of team info fields from :class:`~src.scrapers.team.TeamInfoScraper`.
        """
        COL_MAP = {
            "team_name": "team_name",
            "manager": "manager",
            "available_funds": "available_funds",
            "financial_situation": "financial_situation",
            "wages_sum": "wages_sum",
            "wage_roof": "wage_roof",
            "academy": "academy",
            "players_count": "players_count",
            "age_average": "age_average",
            "players_value": "players_value",
            "team_reputation": "team_reputation",
            "current_division": "current_division",
            "fan_club_size": "fan_club_size",
        }

        row: dict[str, Any] = {"id": 1}
        for src_key, db_key in COL_MAP.items():
            if src_key in info:
                row[db_key] = str(info[src_key]) if info[src_key] is not None else "N/A"

        try:
            self.client.table("team_info").upsert(row).execute()
            logger.info("Upserted team info to Supabase")
        except Exception as e:
            logger.error("Failed to upsert team_info: %s", e)

    # ------------------------------------------------------------------
    # opponent_scout_results table
    # ------------------------------------------------------------------

    def delete_opponent_scout_results_by_team(self, team_id: str) -> None:
        """Delete all existing scout results for a given team.

        Called before re-scouting so stale players (who left the team) are
        removed rather than left as ghost rows.

        Args:
            team_id: The team ID whose rows should be deleted.
        """
        try:
            self.client.table("opponent_scout_results").delete().eq("team_id", team_id).execute()
            logger.info("Cleared old scout results for team_id=%s", team_id)
        except Exception as e:
            logger.error("Failed to clear old scout results for team_id=%s: %s", team_id, e)

    def upsert_opponent_scout_results(self, results: list[dict[str, Any]]) -> None:
        """Upsert opponent scout match records.

        Args:
            results: List of dicts with keys team_id, player_id, team_name,
                player_name, position, player_link, scouted_at.
        """
        if not results:
            return
        self._upsert_batched("opponent_scout_results", results)
        logger.info("Upserted %d rows to 'opponent_scout_results'", len(results))

    def get_all_opponent_scout_results(self) -> list[dict[str, Any]]:
        """Fetch all opponent scout results ordered by scouted_at descending.

        Returns:
            List of row dicts, or an empty list on error.
        """
        try:
            resp = (
                self.client.table("opponent_scout_results")
                .select("*")
                .order("scouted_at", desc=True)
                .execute()
            )
            return resp.data or []
        except Exception as e:
            logger.error("Failed to fetch opponent_scout_results: %s", e)
            return []

    # ------------------------------------------------------------------
    # ext_skill_history table (PManager Helper extension)
    # ------------------------------------------------------------------

    def record_skill_history(self, records: list[dict[str, Any]]) -> int:
        """Add today's squad skills to ``ext_skill_history`` where they changed.

        Args:
            records: Squad scraper output.

        Returns:
            Number of rows written.
        """
        latest: dict[int, list[int]] = {}
        offset = 0
        while True:
            page = (
                self.client.table("ext_skill_history")
                .select("player_id, skills")
                .order("day")
                .range(offset, offset + 999)
                .execute()
                .data
            )
            for row in page:  # ordered by day, so the last one per player wins
                latest[row["player_id"]] = row["skills"]
            if len(page) < 1000:
                break
            offset += 1000

        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        rows = build_skill_history_rows(records, latest, day)
        if rows:
            self._upsert_batched("ext_skill_history", rows)
        logger.info("Skill history: %d changed players recorded for %s", len(rows), day)
        return len(rows)

    # ------------------------------------------------------------------
    # my_squad table
    # ------------------------------------------------------------------

    def upsert_my_squad(self, records: list[dict[str, Any]]) -> None:
        """Full-replace the ``my_squad`` table with fresh squad membership.

        Deletes all existing rows, then inserts the provided records so that
        players who left the squad are automatically removed.

        Args:
            records: List of dicts with keys ``player_id`` (str) and
                ``position`` (str).
        """
        if not records:
            logger.warning("upsert_my_squad called with empty records — skipping")
            return

        try:
            self.client.table("my_squad").delete().neq("player_id", "0").execute()
            logger.info("Cleared all rows from 'my_squad'")
        except Exception as e:
            logger.error("Failed to clear my_squad: %s", e)

        rows = [
            {"player_id": str(r["player_id"]), "position": r["position"]}
            for r in records
        ]
        try:
            self.client.table("my_squad").insert(rows).execute()
            logger.info("Inserted %d rows into 'my_squad'", len(rows))
        except Exception as e:
            logger.error("Failed to insert my_squad rows: %s", e)

    def get_my_squad_with_skills(self) -> list[dict[str, Any]]:
        """Fetch squad members joined with their player profiles.

        Returns:
            List of dicts with ``player_id``, ``position``, ``synced_at``
            and a nested ``players`` dict containing ``name``, ``age``,
            ``quality``, ``potential`` and ``skills`` JSONB.
        """
        try:
            resp = (
                self.client.table("my_squad")
                .select("player_id, position, synced_at, players(name, age, quality, potential, skills)")
                .execute()
            )
            return resp.data or []
        except Exception as e:
            logger.error("Failed to fetch my_squad with skills: %s", e)
            return []

    def get_team_info(self) -> dict[str, Any] | None:
        """Fetch the single team info row.

        Returns:
            Team info row dict, or ``None`` if not found or on error.
        """
        try:
            resp = self.client.table("team_info").select("*").eq("id", 1).execute()
            if resp.data:
                return resp.data[0]
            return None
        except Exception as e:
            logger.error("Failed to fetch team_info: %s", e)
            return None

    # ------------------------------------------------------------------
    # upcoming_fixtures table
    # ------------------------------------------------------------------

    def upsert_upcoming_fixtures(self, fixtures: list[dict]) -> None:
        """Replace all fixtures for a season (delete-then-insert to avoid stale PK duplicates).

        Upcoming fixtures use a generated match_id; once a match result is
        available the scraper gets the real jogo_id, producing a different PK.
        A plain upsert would leave both rows in the table.  Deleting the season
        first ensures only the latest scrape survives.
        """
        if not fixtures:
            return
        season = fixtures[0].get("season")
        if season:
            try:
                self.client.table("upcoming_fixtures").delete().eq("season", season).execute()
                logger.info("Cleared existing fixtures for season %s", season)
            except Exception as e:
                logger.error("Failed to clear fixtures for season %s: %s", season, e)
        records = [{k: self._to_native(v) for k, v in f.items()} for f in fixtures]
        self._upsert_batched("upcoming_fixtures", records)
        logger.info("Inserted %d upcoming fixtures", len(records))

    def get_upcoming_fixtures(self, season: str) -> list[dict]:
        try:
            res = (
                self.client.table("upcoming_fixtures")
                .select("*")
                .eq("season", season)
                .order("match_date")
                .execute()
            )
            return res.data or []
        except Exception as exc:
            logger.error("Failed to fetch upcoming_fixtures: %s", exc)
            return []

    # ------------------------------------------------------------------
    # fixture_analysis table
    # ------------------------------------------------------------------

    def upsert_fixture_analysis(self, data: dict) -> None:
        try:
            record = {k: self._to_native(v) for k, v in data.items()}
            self.client.table("fixture_analysis").upsert(record).execute()
            logger.info("Upserted fixture_analysis for %s", data.get("opponent_team_id"))
        except Exception as exc:
            logger.error("Failed to upsert fixture_analysis: %s", exc)

    def get_fixture_analysis(self, opponent_team_id: str) -> dict | None:
        try:
            res = (
                self.client.table("fixture_analysis")
                .select("*")
                .eq("opponent_team_id", opponent_team_id)
                .maybe_single()
                .execute()
            )
            return res.data
        except Exception as exc:
            logger.error("Failed to fetch fixture_analysis for %s: %s", opponent_team_id, exc)
            return None

    # ------------------------------------------------------------------
    # match_reports table
    # ------------------------------------------------------------------

    def upsert_match_report(self, data: dict) -> None:
        """Upsert a post-match report row into match_reports."""
        record = {k: self._to_native(v) for k, v in data.items()}
        try:
            self.client.table("match_reports").upsert(record).execute()
            logger.info("Upserted match_report for match_id=%s", data.get("match_id"))
        except Exception as exc:
            logger.error("Failed to upsert match_report %s: %s", data.get("match_id"), exc)

    def update_match_report(self, match_id: str, **fields) -> None:
        """Update specific fields on a match_reports row."""
        clean = {k: self._to_native(v) for k, v in fields.items()}
        try:
            self.client.table("match_reports").update(clean).eq("match_id", match_id).execute()
        except Exception as exc:
            logger.error("Failed to update match_report %s: %s", match_id, exc)

    def get_match_report(self, match_id: str) -> dict | None:
        """Fetch one match_reports row by match_id."""
        try:
            res = (
                self.client.table("match_reports")
                .select("*")
                .eq("match_id", match_id)
                .maybe_single()
                .execute()
            )
            return res.data if res else None
        except Exception as exc:
            logger.error("Failed to fetch match_report %s: %s", match_id, exc)
            return None

    def get_pending_match_reports(self, lookback_days: int = 7) -> list[dict]:
        """Return recently completed fixtures whose round has no generated podcast script.

        A fixture is pending when its round (date + match_type) does not yet have
        a row in round_reports with generated_at set.  Checking round_reports
        (not match_reports.script_generated_at) ensures old per-match runs don't
        block the new per-round pipeline.

        Args:
            lookback_days: How many days back to look for completed matches.
        """
        import re

        def _safe(text: str) -> str:
            return re.sub(r"[^\w\-]", "_", text).strip("_") or "Unknown"

        def _rkey(date: str, match_type: str) -> str:
            return f"{date[:10]}___{_safe(match_type)}"

        try:
            cutoff = (
                datetime.now(tz=timezone.utc) - timedelta(days=lookback_days)
            ).isoformat()

            # Completed fixtures within the lookback window
            fixtures_resp = (
                self.client.table("upcoming_fixtures")
                .select("*")
                .neq("result", "")
                .gte("match_date", cutoff)
                .order("match_date")
                .execute()
            )
            all_fixtures = [f for f in (fixtures_resp.data or []) if f.get("result")]

            if not all_fixtures:
                return []

            # Round keys that already have a generated script
            done_resp = (
                self.client.table("round_reports")
                .select("round_key")
                .not_.is_("generated_at", "null")
                .execute()
            )
            done_round_keys = {r["round_key"] for r in (done_resp.data or [])}

            pending = [
                f for f in all_fixtures
                if _rkey(
                    (f.get("match_date") or "")[:10],
                    f.get("match_type") or "League",
                ) not in done_round_keys
            ]
            logger.info(
                "Pending podcast matches: %d of %d completed fixtures",
                len(pending), len(all_fixtures),
            )
            return pending
        except Exception as exc:
            logger.error("Failed to fetch pending match reports: %s", exc)
            return []

    # ------------------------------------------------------------------
    # round_reports table
    # ------------------------------------------------------------------

    def upsert_round_report(self, data: dict) -> None:
        """Upsert a round-level podcast report row."""
        record = {k: self._to_native(v) for k, v in data.items()}
        try:
            self.client.table("round_reports").upsert(record).execute()
            logger.info("Upserted round_report for round_key=%s", data.get("round_key"))
        except Exception as exc:
            logger.error("Failed to upsert round_report %s: %s", data.get("round_key"), exc)

    def get_round_report(self, round_key: str) -> dict | None:
        """Fetch one round_reports row by round_key."""
        try:
            res = (
                self.client.table("round_reports")
                .select("*")
                .eq("round_key", round_key)
                .maybe_single()
                .execute()
            )
            return res.data if res else None
        except Exception as exc:
            logger.error("Failed to fetch round_report %s: %s", round_key, exc)
            return None

    def get_all_round_reports(self) -> list[dict]:
        """Fetch all round_reports ordered by date descending."""
        try:
            resp = (
                self.client.table("round_reports")
                .select("round_key, date, competition, match_summaries, generated_at")
                .order("date", desc=True)
                .execute()
            )
            return resp.data or []
        except Exception as exc:
            logger.error("Failed to fetch round_reports: %s", exc)
            return []

    def get_recent_league_match_reports(self, lookback_days: int = 7) -> list[dict]:
        """Return match_reports from the last N days that have league_matchday_results.

        Used to find other matches from the same league rounds (e.g. all 5 matches
        in a round) that haven't been scripted yet.
        """
        try:
            cutoff = (
                datetime.now(tz=timezone.utc) - timedelta(days=lookback_days)
            ).isoformat()
            resp = (
                self.client.table("match_reports")
                .select("match_id, league_matchday_results, scraped_at")
                .gte("scraped_at", cutoff)
                .not_.is_("league_matchday_results", "null")
                .execute()
            )
            return [r for r in (resp.data or []) if r.get("league_matchday_results")]
        except Exception as exc:
            logger.error("Failed to fetch recent league match reports: %s", exc)
            return []

    def get_fixture_by_match_id(self, match_id: str) -> dict | None:
        """Fetch one upcoming_fixtures row by match_id."""
        try:
            res = (
                self.client.table("upcoming_fixtures")
                .select("*")
                .eq("match_id", str(match_id))
                .maybe_single()
                .execute()
            )
            return res.data if res else None
        except Exception as exc:
            logger.error("Failed to fetch fixture %s: %s", match_id, exc)
            return None

    def get_next_fixture(self, after_date: str) -> dict | None:
        """Return the earliest upcoming fixture after the given ISO date string."""
        try:
            res = (
                self.client.table("upcoming_fixtures")
                .select("*")
                .gt("match_date", after_date)
                .is_("result", "null")
                .order("match_date")
                .limit(1)
                .execute()
            )
            if res.data:
                return res.data[0]
            # Also check empty result (no-score upcoming)
            res2 = (
                self.client.table("upcoming_fixtures")
                .select("*")
                .gt("match_date", after_date)
                .eq("result", "")
                .order("match_date")
                .limit(1)
                .execute()
            )
            return res2.data[0] if res2.data else None
        except Exception as exc:
            logger.error("Failed to fetch next fixture: %s", exc)
            return None

    # ------------------------------------------------------------------
    # league_match_results table
    # ------------------------------------------------------------------

    def upsert_league_match_results(self, records: list[dict[str, Any]]) -> None:
        """Upsert structured per-match results into league_match_results.

        Args:
            records: List of match dicts from match_doc_parser.parse_source_doc().
        """
        rows: list[dict[str, Any]] = []
        for rec in records:
            game_id = rec.get("game_id")
            if not game_id:
                logger.warning("Skipping match with no game_id: %s vs %s", rec.get("home_team"), rec.get("away_team"))
                continue
            row = {k: self._to_native(v) for k, v in rec.items()}
            row["game_id"] = str(game_id)
            rows.append(row)

        if not rows:
            return

        self._upsert_batched("league_match_results", rows)
        logger.info("Upserted %d rows to 'league_match_results'", len(rows))

    def get_league_match_results_by_round(self, round_key: str) -> list[dict[str, Any]]:
        """Fetch all match results for a given round_key.

        Args:
            round_key: Round identifier e.g. "2026-05-30___Rnd__12_Lg_".

        Returns:
            List of match row dicts, or an empty list on error.
        """
        try:
            resp = (
                self.client.table("league_match_results")
                .select("*")
                .eq("round_key", round_key)
                .order("game_id")
                .execute()
            )
            return resp.data or []
        except Exception as e:
            logger.error("Failed to fetch league_match_results for round %s: %s", round_key, e)
            return []

    def get_league_match_results_by_team(
        self,
        team_name: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Fetch recent matches involving a team (home or away).

        Used for AT trend analysis.

        Args:
            team_name: Exact team name string.
            limit: Maximum number of rows to return.

        Returns:
            List of match row dicts ordered by match_date descending.
        """
        try:
            home_resp = (
                self.client.table("league_match_results")
                .select("*")
                .eq("home_team", team_name)
                .order("match_date", desc=True)
                .limit(limit)
                .execute()
            )
            away_resp = (
                self.client.table("league_match_results")
                .select("*")
                .eq("away_team", team_name)
                .order("match_date", desc=True)
                .limit(limit)
                .execute()
            )
            combined = (home_resp.data or []) + (away_resp.data or [])
            combined.sort(key=lambda r: r.get("match_date") or "", reverse=True)
            return combined[:limit]
        except Exception as e:
            logger.error("Failed to fetch league_match_results for team %s: %s", team_name, e)
            return []

    def get_all_league_match_game_ids(self) -> list[str]:
        """Return all game_id values already in league_match_results."""
        try:
            resp = self.client.table("league_match_results").select("game_id").execute()
            return [r["game_id"] for r in (resp.data or [])]
        except Exception as e:
            logger.error("Failed to fetch league_match_results game_ids: %s", e)
            return []

    # ------------------------------------------------------------------
    # players table — proxy lookup
    # ------------------------------------------------------------------

    def find_proxy_players(
        self,
        position_prefix: str,
        age: int,
        quality: str,
        archetype: str,
        limit: int = 5,
    ) -> list[dict]:
        """Find similar players for skill estimation.

        position_prefix: 'GK', 'D', 'M', or 'F' (GK is exact; others use startswith in Python)
        archetype: 'speed' | 'strength'
        Returns up to `limit` player dicts with 'skills' key.
        """
        # Fetch candidates by age + quality (PostgREST can't do LIKE on position)
        res = (
            self.client.table("players")
            .select("id, position, skills")
            .eq("age", age)
            .eq("quality", quality)
            .execute()
        )
        all_rows = res.data or []

        # Filter by position prefix
        if position_prefix == "GK":
            rows = [r for r in all_rows if r.get("position", "") == "GK"]
        else:
            rows = [r for r in all_rows if r.get("position", "").startswith(position_prefix)]

        def matches_archetype(skills: dict) -> bool:
            spd = skills.get("Speed", 0) if skills else 0
            str_ = skills.get("Strength", 0) if skills else 0
            return (spd > str_) if archetype == "speed" else (str_ > spd)

        # Try with archetype filter first
        matching = [r for r in rows if r.get("skills") and matches_archetype(r["skills"])]

        # Fallback 1: drop archetype, keep position + age + quality
        if len(matching) < 3:
            matching = rows

        # Fallback 2: drop quality too, retry with just position + age
        if len(matching) < 3:
            res2 = (
                self.client.table("players")
                .select("id, position, skills")
                .eq("age", age)
                .execute()
            )
            all2 = res2.data or []
            if position_prefix == "GK":
                matching = [r for r in all2 if r.get("position", "") == "GK"]
            else:
                matching = [r for r in all2 if r.get("position", "").startswith(position_prefix)]

        return matching[:limit]
