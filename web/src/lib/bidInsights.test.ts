import { describe, expect, it } from "vitest";

import { percentile, suggestPrices, summarize, type SoldRow } from "./bidInsights";

const row = (bids_count: number | null, bids_avg: number | null, sale_price: number | null) =>
  ({ bids_count, bids_avg, sale_price }) as SoldRow;

describe("percentile", () => {
  it("interpolates between values like Postgres percentile_cont", () => {
    expect(percentile([1, 2, 3, 4], 0.5)).toBe(2.5);
    expect(percentile([1, 2, 3, 4], 0.9)).toBeCloseTo(3.7);
    expect(percentile([7], 0.75)).toBe(7);
  });
});

describe("summarize", () => {
  const groups = summarize([
    row(1, 100, 101),
    row(2, 100, 110),
    row(3, 100, 120),
    row(4, 100, 150),
    row(9, 100, 250),
    row(0, null, 500),
    row(null, null, 500),
    row(2, 100, null),
  ]);

  it("groups sale price over average by number of bids, ignoring rows without both", () => {
    expect(groups.map((g) => [g.key, g.count])).toEqual([["1", 1], ["2-3", 2], ["4+", 2], ["all", 5]]);
    expect(groups[1].ratios?.p50).toBeCloseTo(1.15);
    expect(groups[2].ratios?.p50).toBeCloseTo(2);
  });

  it("leaves a group with no sales without figures", () => {
    expect(summarize([])[0]).toMatchObject({ count: 0, ratios: null });
  });
});

describe("suggestPrices", () => {
  const groups = summarize([row(2, 1_000_000, 1_040_000), row(3, 1_000_000, 1_060_000)]);

  it("multiplies the average by the group ratios and rounds up to a thousand", () => {
    expect(suggestPrices(groups, 2, 2_000_500, 0)?.prices).toEqual({ p50: 2_101_000, p75: 2_111_000, p90: 2_117_000 });
  });

  it("never suggests less than the asking price", () => {
    expect(suggestPrices(groups, 3, 1_000_000, 1_500_000)?.prices).toEqual({ p50: 1_500_000, p75: 1_500_000, p90: 1_500_000 });
  });

  it("gives nothing without a bid, an average or sales to compare with", () => {
    expect(suggestPrices(groups, 0, 1_000_000, 0)).toBeNull();
    expect(suggestPrices(groups, 2, 0, 0)).toBeNull();
    expect(suggestPrices(groups, 5, 1_000_000, 0)).toBeNull();
  });
});
