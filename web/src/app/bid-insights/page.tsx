import { supabase } from "@/lib/supabase";
import type { SoldRow } from "@/lib/bidInsights";
import BidInsightsClient from "./BidInsightsClient";

export const revalidate = 60;

const FETCH_SIZE = 1000; // most rows one Supabase request returns

async function getSales(): Promise<{ rows: SoldRow[]; error: string | null }> {
  const rows: SoldRow[] = [];
  while (true) {
    const { data, error } = await supabase
      .from("listing_history")
      .select("player_id,name,position,deadline,bids_count,bids_avg,asking_price,estimated_value,sale_price,buyer_team")
      .eq("status", "sold")
      .order("deadline", { ascending: false })
      .order("player_id")
      .range(rows.length, rows.length + FETCH_SIZE - 1);
    if (error) return { rows: [], error: error.message };
    rows.push(...((data as SoldRow[]) ?? []));
    if (!data || data.length < FETCH_SIZE) return { rows, error: null };
  }
}

export default async function BidInsightsPage() {
  const { rows, error } = await getSales();
  return <BidInsightsClient rows={rows} error={error} />;
}
