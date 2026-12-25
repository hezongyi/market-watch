import { api } from "../../api";
import type { CaptureSource } from "./trading";
import type { PlanBar as Bar } from "./PlanCandleChart";

// Display confirmed observations even when individual M1 samples are missing.
// Execution coverage is checked separately by OMS. Never manufacture missing candles.
export async function readBars(
  candle: CaptureSource & { timeframe: string },
  before: number,
  signal: AbortSignal,
) {
  const query = new URLSearchParams({
    timeframe: candle.timeframe,
    revision_id: candle.revision_id,
    count: "512",
    before: String(before),
  });
  const page = await api<{ bars: Bar[] }>(
    `/market-data/composites/${encodeURIComponent(candle.composite_id)}/chart?${query}`,
    undefined,
    signal,
  );
  return page.bars.filter(
    (row) => row.source_confirmed && row.time_closed !== false && row.end <= before && row.start < row.end,
  );
}
