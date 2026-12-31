/**
 * Shared formatting and colour-classification utilities for the dashboard.
 *
 * All functions are pure and dependency-free so they can be used in both
 * server and client components.
 */

import { toZonedTime, fromZonedTime, format, formatInTimeZone } from "date-fns-tz";

import {
  MARGIN_HIGH_THRESHOLD,
  MARGIN_MED_THRESHOLD,
  ROI_HIGH_THRESHOLD,
  ROI_MED_THRESHOLD,
} from "./constants"; // relative: vitest has no "@" alias

const BKK = "Asia/Bangkok"; // display timezone UTC+7

// Deadlines are stored as the game's own wall clock with no offset. The game keeps Portuguese time (UTC+1 in summer, UTC+0 from
// the last Sunday of October: its clock read UTC on 2026-11-06), so a fixed offset is an hour off for half of the year.
const GAME_TZ = "Europe/Lisbon";

/**
 * Turn a stored deadline into the instant it means.
 *
 * @param value - ISO / PostgreSQL timestamp, with or without an offset.
 * @returns The Date, or null when the string is not a timestamp.
 */
export function deadlineDate(value: string): Date | null {
  if (!/^\d{4}-\d{2}-\d{2}/.test(value)) return null;
  const iso = value.replace(" ", "T");
  const date = /Z$|[+-]\d{2}:\d{2}$/.test(iso) ? new Date(iso) : fromZonedTime(iso, GAME_TZ);
  return isNaN(date.getTime()) ? null : date;
}

/** Write an instant as game time in the format deadlines are stored in, so the two compare as text. */
export function gameTime(date: Date): string {
  return formatInTimeZone(date, GAME_TZ, "yyyy-MM-dd HH:mm:ss");
}

/**
 * Parse and format a PManager deadline string into Bangkok time.
 *
 * Accepts ISO strings, PostgreSQL timestamps ("2026-03-30 14:30:00"),
 * and TIMESTAMPTZ strings. Returns "—" for null/unparseable values.
 *
 * @param value - Raw deadline string from Supabase.
 * @returns Formatted string like "30/03/2026, 14:30" or "—".
 */
export function formatDeadline(value: string | null | undefined): string {
  if (!value || value === "N/A") return "—";

  // ISO / PostgreSQL timestamp: "YYYY-MM-DD HH:mm:ss" or "YYYY-MM-DDTHH:mm:ss..."
  const date = deadlineDate(value);
  if (date) return format(toZonedTime(date, BKK), "dd/MM/yyyy, HH:mm", { timeZone: BKK });

  // Raw scraped format: "D/M/YY at HH:MM" or "D/M/YYYY at HH:MM"
  const dmyMatch = value.match(/^(\d{1,2})\/(\d{1,2})\/(\d{2,4})\s+at\s+(\d{1,2}):(\d{2})/i);
  if (dmyMatch) {
    let year = parseInt(dmyMatch[3], 10);
    if (year < 100) year += 2000;
    const date = new Date(year, parseInt(dmyMatch[2], 10) - 1, parseInt(dmyMatch[1], 10), parseInt(dmyMatch[4], 10), parseInt(dmyMatch[5], 10));
    if (!isNaN(date.getTime())) {
      return format(date, "dd/MM/yyyy, HH:mm");
    }
  }

  // "Today at HH:MM" — date unknown (stale), show time only
  const todayMatch = value.match(/today\s+at\s+(\d{1,2}):(\d{2})/i);
  if (todayMatch) return `Today ${todayMatch[1]}:${todayMatch[2]}`;

  // "Tomorrow at HH:MM"
  const tomorrowMatch = value.match(/tomorrow\s+at\s+(\d{1,2}):(\d{2})/i);
  if (tomorrowMatch) return `Tomorrow ${tomorrowMatch[1]}:${tomorrowMatch[2]}`;

  return "—";
}

/**
 * Format a large number as a human-readable string with M/K suffix.
 *
 * Examples:
 *   formatValue(5_000_000) → "5.0M"
 *   formatValue(500_000)   → "500K"
 *   formatValue(999)       → "999"
 */
export function formatValue(n: number): string {
  if (!n && n !== 0) return "—";
  if (Math.abs(n) >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (Math.abs(n) >= 1_000) return `${(n / 1_000).toFixed(0)}K`;
  return String(n);
}

/**
 * Split a quality string into its tier name and 0-100 score.
 *
 * Rows scraped before the score got its own column hold the two glued together
 * ("Excellent76"); newer rows hold the tier alone and the score in `score`.
 *
 * @param quality - Quality string from the database.
 * @param score - Value of the `quality_score` column, when present.
 * @returns The tier name and the score (null when unknown).
 */
export function splitQuality(
  quality: string | null | undefined,
  score?: number | null,
): { tier: string; score: number | null } {
  const m = /^([A-Za-z][A-Za-z ]*?)\s*(\d{1,3})$/.exec((quality ?? "").trim());
  if (m) return { tier: m[1].trim(), score: score ?? Number(m[2]) };
  return { tier: (quality ?? "").trim(), score: score ?? null };
}

/**
 * Return a Tailwind text-colour class based on a player's quality tier.
 *
 * @param quality - Quality string from the database (e.g. "World Class").
 * @returns Tailwind CSS class string.
 */
export function qualityColor(quality: string): string {
  switch (splitQuality(quality).tier) {
    case "World Class":
      return "text-yellow-400";
    case "Formidable":
      return "text-purple-400";
    case "Excellent":
      return "text-blue-400";
    case "Good":
      return "text-green-400";
    default:
      return "text-gray-400";
  }
}

/**
 * Return a Tailwind text-colour class based on an ROI percentage value.
 *
 * @param roiValue - ROI percentage (e.g. 150 for 150%).
 * @returns Tailwind CSS class string.
 */
export function roiColor(roiValue: number): string {
  if (roiValue >= ROI_HIGH_THRESHOLD) return "text-emerald-400";
  if (roiValue >= ROI_MED_THRESHOLD) return "text-yellow-400";
  return "text-red-400";
}

/**
 * Return a Tailwind text-colour class based on a profit margin percentage.
 *
 * @param margin - Profit margin percentage (e.g. 75 for 75%).
 * @returns Tailwind CSS class string.
 */
export function marginColor(margin: number): string {
  if (margin >= MARGIN_HIGH_THRESHOLD) return "text-emerald-400";
  if (margin >= MARGIN_MED_THRESHOLD) return "text-yellow-400";
  return "text-red-400";
}
