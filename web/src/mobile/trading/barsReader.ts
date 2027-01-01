import { api } from "../../api";
import type { CaptureSource } from "./trading";
import type { PlanBar as Bar } from "./PlanCandleChart";
// Display confirmed observations even when individual M1 samples are missing.
// Execution coverage is checked separately by OMS. Never manufacture missing candles.
export async function readBarsWith(
  api: typeof import("../../api").api,
  candle: CaptureSource & { timeframe: string },
  before: number,
  signal: AbortSignal,
  count = 512,
) {
  const query = new URLSearchParams({
    timeframe: candle.timeframe,
    revision_id: candle.revision_id,
    count: String(count),
    before: String(before),
  });
  const page = await api<{
    bars: Bar[];
    composite_id?: string;
    revision_id?: string;
    timeframe?: string;
  }>(
    `/market-data/composites/${encodeURIComponent(candle.composite_id)}/chart?${query}`,
    undefined,
    signal,
  );
  if (
    (page.timeframe && page.timeframe !== candle.timeframe) ||
    (page.composite_id && page.composite_id !== candle.composite_id) ||
    (page.revision_id && page.revision_id !== candle.revision_id)
  ) {
    throw Error("行情版本已变化，请重新读取");
  }
  return page.bars.filter(
    (row) =>
      row.source_confirmed &&
      row.time_closed !== false &&
      row.end <= before &&
      row.start < row.end,
  );
}

export const readBars = readBarsWith.bind(null, api);
