"use client";

import { useState } from "react";
import { AlertCircle, ChartColumn, ChevronLeft, ChevronRight } from "lucide-react";

import { byBidCount, isComparable, suggestPrices, summarize, type SoldRow } from "@/lib/bidInsights";
import { PAGE_SIZE } from "@/lib/constants";
import { formatDeadline } from "@/lib/utils";

const SMALL_SAMPLE = 30; // fewer sales than this and one odd auction moves the figures

const money = (n: number | null) => (n === null ? "—" : n.toLocaleString("en-US"));
const times = (ratio: number) => `×${ratio.toFixed(2)}`;
const digits = (text: string) => Number(text.replace(/\D/g, ""));

const CARD = "bg-neutral-900/40 border border-neutral-800 rounded-xl";
const INPUT = "bg-neutral-950 border border-neutral-700 text-sm rounded-lg px-3 py-2 text-neutral-200 w-full outline-none focus:border-amber-500";
const LABEL = "text-[10px] uppercase tracking-wider font-semibold text-neutral-500 flex flex-col gap-1";
const HEAD = "px-4 py-3 text-[10px] uppercase tracking-wider font-semibold text-neutral-500 whitespace-nowrap";
const CELL = "px-4 py-3 whitespace-nowrap tabular-nums";

export default function BidInsightsClient({ rows, error }: { rows: SoldRow[]; error: string | null }) {
  const [bids, setBids] = useState("");
  const [avg, setAvg] = useState("");
  const [asking, setAsking] = useState("");
  const [search, setSearch] = useState("");
  const [page, setPage] = useState(1);

  const sales = rows.filter(isComparable);
  const groups = summarize(sales);
  const suggestion = suggestPrices([...byBidCount(sales), ...groups], digits(bids), digits(avg), digits(asking));

  const found = sales.filter((r) => (r.name ?? "").toLowerCase().includes(search.trim().toLowerCase()));
  const totalPages = Math.max(1, Math.ceil(found.length / PAGE_SIZE));
  const shown = found.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-3xl font-bold bg-linear-to-r from-amber-400 to-orange-400 bg-clip-text text-transparent flex items-center gap-3">
          <ChartColumn size={32} className="text-amber-400" />
          Bid Insights
        </h1>
        <p className="text-neutral-400 mt-2">
          Sale price compared with the average bid read in the last 30 minutes of the listing, from {sales.length} sales that had bids.
        </p>
      </div>

      {error && (
        <div className="flex items-center gap-2 text-red-400 bg-red-950/30 border border-red-900 rounded-xl p-4">
          <AlertCircle size={18} /> {error}
        </div>
      )}

      <section className={`${CARD} overflow-x-auto`}>
        <table className="w-full text-sm text-left">
          <thead className="border-b border-neutral-800">
            <tr>
              <th className={HEAD}>Bids on the listing</th>
              <th className={HEAD}>Sales</th>
              <th className={HEAD}>25% sold within</th>
              <th className={HEAD}>50% sold within</th>
              <th className={HEAD}>75% sold within</th>
              <th className={HEAD}>90% sold within</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-neutral-800">
            {byBidCount(sales).map((g) => (
              <tr key={g.key} className={g.key === "all" ? "font-semibold" : ""}>
                <td className={CELL}>{g.label}</td>
                <td className={CELL}>
                  {g.count}
                  {g.count > 0 && g.count < SMALL_SAMPLE && <span className="ml-2 text-xs text-yellow-500">few sales</span>}
                </td>
                {[g.ratios?.p25, g.ratios?.p50, g.ratios?.p75, g.ratios?.p90].map((ratio, i) => (
                  <td key={i} className={CELL}>{ratio ? times(ratio) : "—"}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
        <p className="px-4 py-3 text-xs text-neutral-500 border-t border-neutral-800">×1.10 means the player sold for 10% more than the average bid.</p>
      </section>

      <section className={`${CARD} p-5 space-y-4`}>
        <h2 className="text-lg font-semibold text-neutral-200">Price calculator</h2>
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
          <label className={LABEL}>
            Bids
            <input className={INPUT} inputMode="numeric" placeholder="e.g. 3" value={bids} onChange={(e) => setBids(e.target.value)} />
          </label>
          <label className={LABEL}>
            Average bid
            <input className={INPUT} inputMode="numeric" placeholder="e.g. 4,216,950" value={avg} onChange={(e) => setAvg(e.target.value)} />
          </label>
          <label className={LABEL}>
            Asking price (optional)
            <input className={INPUT} inputMode="numeric" placeholder="e.g. 3,000,000" value={asking} onChange={(e) => setAsking(e.target.value)} />
          </label>
        </div>
        {suggestion ? (
          <>
            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              {([["Covers 50% of past sales", suggestion.prices.p50], ["Covers 75%", suggestion.prices.p75], ["Covers 90%", suggestion.prices.p90]] as const).map(
                ([title, price]) => (
                  <div key={title} className="bg-neutral-950 border border-neutral-800 rounded-lg p-4">
                    <p className="text-xs text-neutral-500">{title}</p>
                    <p className="text-2xl font-bold text-amber-400 tabular-nums">{money(price)}</p>
                  </div>
                ),
              )}
            </div>
            <p className="text-xs text-neutral-500">
              Based on {suggestion.group.count} sales with {suggestion.group.label}. An estimate from past prices, not a guarantee of winning.
            </p>
          </>
        ) : (
          <p className="text-sm text-neutral-500">Enter the number of bids and the average bid from the negotiation page.</p>
        )}
      </section>

      <section className="space-y-3">
        <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-3">
          <h2 className="text-lg font-semibold text-neutral-200">Past sales</h2>
          <input
            aria-label="Search sales by player name"
            className={`${INPUT} sm:w-64`}
            placeholder="Search name"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setPage(1);
            }}
          />
        </div>
        <div className={`${CARD} overflow-x-auto`}>
          <table className="w-full text-sm text-left">
            <thead className="border-b border-neutral-800">
              <tr>
                {["Player", "Pos", "Est. value", "Deadline", "Bids", "Average bid", "Asking", "Sale price", "Sale / average", "Buyer"].map((title) => (
                  <th key={title} className={HEAD}>{title}</th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-neutral-800">
              {shown.map((r) => (
                <tr key={`${r.player_id}-${r.deadline}`} className="hover:bg-neutral-800/40">
                  <td className={CELL}>{r.name ?? r.player_id}</td>
                  <td className={CELL}>{r.position ?? "—"}</td>
                  <td className={CELL}>{money(r.estimated_value)}</td>
                  <td className={CELL}>{formatDeadline(r.deadline)}</td>
                  <td className={CELL}>{r.bids_count}</td>
                  <td className={CELL}>{money(r.bids_avg)}</td>
                  <td className={CELL}>{money(r.asking_price)}</td>
                  <td className={`${CELL} font-semibold text-neutral-100`}>{money(r.sale_price)}</td>
                  <td className={`${CELL} text-amber-400`}>{times(r.sale_price! / r.bids_avg!)}</td>
                  <td className={CELL}>{r.buyer_team ?? "—"}</td>
                </tr>
              ))}
              {shown.length === 0 && (
                <tr>
                  <td className="px-4 py-8 text-center text-neutral-500" colSpan={10}>No sales found.</td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        <div className="flex items-center justify-end gap-3 text-sm text-neutral-400">
          <button aria-label="Previous page" className="p-2 rounded-lg hover:bg-neutral-800 disabled:opacity-30" disabled={page <= 1} onClick={() => setPage(page - 1)}>
            <ChevronLeft size={16} />
          </button>
          Page {page} of {totalPages}
          <button aria-label="Next page" className="p-2 rounded-lg hover:bg-neutral-800 disabled:opacity-30" disabled={page >= totalPages} onClick={() => setPage(page + 1)}>
            <ChevronRight size={16} />
          </button>
        </div>
      </section>
    </div>
  );
}
