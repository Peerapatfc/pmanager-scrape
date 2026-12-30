/**
 * How sale prices compare with the average bid seen shortly before a listing closed (`listing_history`).
 */

export interface SoldRow {
  player_id: string;
  name: string | null;
  position: string | null;
  deadline: string;
  bids_count: number | null;
  bids_avg: number | null;
  asking_price: number | null;
  estimated_value: number | null;
  sale_price: number | null;
  buyer_team: string | null;
}

export interface Percentiles {
  p25: number;
  p50: number;
  p75: number;
  p90: number;
}

export interface BidGroup {
  key: string;
  label: string;
  min: number;
  max: number;
  count: number;
  /** Sale price divided by the average bid; null when the group has no sales. */
  ratios: Percentiles | null;
}

const GROUPS = [
  { key: "1", label: "1 bid", min: 1, max: 1 },
  { key: "2-3", label: "2–3 bids", min: 2, max: 3 },
  { key: "4+", label: "4 bids or more", min: 4, max: Infinity },
  { key: "all", label: "All", min: 1, max: Infinity },
];

// The table lists each number of bids on its own; GROUPS above is what a number with too few sales falls back to.
const MIN_SAMPLES = 10; // same as auto-bid
const TABLE_GROUPS = [
  ...Array.from({ length: 9 }, (_, i) => ({ key: `${i + 1}`, label: i ? `${i + 1} bids` : "1 bid", min: i + 1, max: i + 1 })),
  { key: "10+", label: "10 bids or more", min: 10, max: Infinity },
  GROUPS[GROUPS.length - 1],
];

/** Value at fraction `q` of an ascending list, interpolated like Postgres `percentile_cont`. */
export function percentile(sorted: number[], q: number): number {
  const at = (sorted.length - 1) * q;
  const low = Math.floor(at);
  return sorted[low] + (at - low) * (sorted[Math.ceil(at)] - sorted[low]);
}

/** Whether a sale can be compared: it had bids, with their average, and a price. */
export function isComparable(row: SoldRow): boolean {
  return !!row.bids_count && !!row.bids_avg && !!row.sale_price;
}

export function summarize(rows: SoldRow[]): BidGroup[] {
  return summarizeInto(GROUPS, rows);
}

export function byBidCount(rows: SoldRow[]): BidGroup[] {
  return summarizeInto(TABLE_GROUPS, rows);
}

function summarizeInto(groups: typeof GROUPS, rows: SoldRow[]): BidGroup[] {
  const sales = rows.filter(isComparable);
  return groups.map((group) => {
    const ratios = sales
      .filter((r) => r.bids_count! >= group.min && r.bids_count! <= group.max)
      .map((r) => r.sale_price! / r.bids_avg!)
      .sort((a, b) => a - b);
    return {
      ...group,
      count: ratios.length,
      ratios: ratios.length
        ? { p25: percentile(ratios, 0.25), p50: percentile(ratios, 0.5), p75: percentile(ratios, 0.75), p90: percentile(ratios, 0.9) }
        : null,
    };
  });
}

/**
 * Prices that would have reached the sale price in 50%, 75% and 90% of the past sales with a similar number of bids.
 *
 * @returns null when there is no bid, no average, or no past sale to compare with.
 */
export function suggestPrices(groups: BidGroup[], bids: number, avg: number, asking: number) {
  // Groups for this exact number come first in `groups`, the wider one last (same choice as auto-bid).
  const matching = groups.filter((g) => g.key !== "all" && bids >= g.min && bids <= g.max);
  const group = matching.find((g) => g.count >= MIN_SAMPLES) ?? matching[matching.length - 1];
  if (!group?.ratios || !(avg > 0)) return null;
  // toFixed drops float noise (2_000_000 * 1.05 = 2100000.0000000005) before rounding up to a thousand
  const price = (ratio: number) => Math.max(asking || 0, Math.ceil(Number((avg * ratio).toFixed(2)) / 1000) * 1000);
  const { p50, p75, p90 } = group.ratios;
  return { group, prices: { p50: price(p50), p75: price(p75), p90: price(p90) } };
}
