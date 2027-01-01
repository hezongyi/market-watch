import { SnapshotContext, useTradingSnapshot, type TradingSnapshotStore } from "./tradingSnapshots";
import { useContext, useEffect, useState } from "react";
import { api } from "../../api";
import type { CaptureSource } from "./trading";
import type { PlanBar as Bar } from "./PlanCandleChart";

// Display confirmed observations even when individual M1 samples are missing.
// Execution coverage is checked separately by OMS. Never manufacture missing candles.
export async function readBars(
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
  }>(`/market-data/composites/${encodeURIComponent(candle.composite_id)}/chart?${query}`, undefined, signal);
  if (
    (page.timeframe && page.timeframe !== candle.timeframe) ||
    (page.composite_id && page.composite_id !== candle.composite_id) ||
    (page.revision_id && page.revision_id !== candle.revision_id)
  ) {
    throw Error("行情版本已变化，请重新读取");
  }
  return page.bars.filter(
    (row) => row.source_confirmed && row.time_closed !== false && row.end <= before && row.start < row.end,
  );
}

export function chartKey(account: string, source: CaptureSource, frame: string) {
  return JSON.stringify(["chart", account, source.composite_id, source.revision_id, source.calendar, frame]);
}
export async function latestBars(
  store: TradingSnapshotStore,
  key: string,
  source: CaptureSource,
  frame: string,
  compact = false,
) {
  const count = compact ? 96 : 512;
  const bars = await store.request(key + ":" + count, (signal) =>
    readBars({ ...source, timeframe: frame }, Date.now(), signal, count),
  );
  if (bars.length) store.put(key, bars, "chart");
  return bars;
}

export function useEntryBars(
  source: CaptureSource | undefined,
  timeframe: string,
  first?: number,
  enabled = true,
  { keepPreview = false, snapshot = false, displayOnly = false } = {},
) {
  const scope = useContext(SnapshotContext);
  const resource = snapshot && scope?.account && source ? chartKey(scope.account, source, timeframe) : "";
  const { value: preview, store } = useTradingSnapshot<Bar[]>(resource);
  const rangeKey = resource && first ? resource + ":" + first : "";
  const { value: range } = useTradingSnapshot<Bar[]>(rangeKey);
  const [page, setPage] = useState<{
    key: string;
    bars: Bar[];
    previous?: Bar[];
    failed: boolean;
  }>();
  const [attempt, setAttempt] = useState(0);
  const key = JSON.stringify([
    resource,
    source?.composite_id,
    source?.revision_id,
    source?.calendar,
    timeframe,
    first,
  ]);
  const id = source?.composite_id,
    revision = source?.revision_id,
    calendar = source?.calendar;
  useEffect(() => {
    if (!enabled || !id || id.startsWith("mt4-btc:") || !revision || !calendar) {
      setPage(undefined);
      return;
    }
    const controller = new AbortController();
    let timer: number;
    async function load() {
      if (document.hidden || !navigator.onLine || controller.signal.aborted) return;
      // Only the entry thumbnail keeps its snapshot while refreshing. The
      // order chart and line picker must still invalidate their selection.
      if (!keepPreview) setPage(undefined);
      let bars: Bar[] = [];
      let failed = false;
      try {
        let before = Date.now();
        while (!controller.signal.aborted) {
          const source = { composite_id: id!, revision_id: revision!, calendar: calendar! };
          // A just-fetched display preview may be reused even during a market closure.
          // Restored candles, entry calculations and price picking always require a fresh read.
          const recent =
            resource &&
            store &&
            displayOnly &&
            !attempt &&
            !bars.length &&
            store.local(resource) &&
            store.recent(resource, 30000)
              ? store.get<Bar[]>(resource)
              : undefined;
          const part =
            recent ??
            (resource && store && !bars.length
              ? await latestBars(store, resource, source, timeframe, displayOnly && !first)
              : await readBars({ ...source, timeframe }, before, controller.signal));
          if (!part.length || part[0].start >= before) break;
          bars = part.concat(bars);
          before = part[0].start;
          if (!first || before <= first) break;
        }
      } catch {
        failed = true;
        bars = [];
      }
      if (controller.signal.aborted) return;
      if (rangeKey && bars.length && bars[0].start <= first!) store?.put(rangeKey, bars, "chart");
      // On failure keep only an inert thumbnail. Never give it to price picking,
      // the full chart, ATR calculation or risk estimates as fresh bars.
      setPage((old) => ({
        key,
        bars,
        failed,
        previous: keepPreview && failed && old?.key === key ? (old.previous ?? old.bars) : undefined,
      }));
      const last = bars.at(-1);
      const delay = last ? last.end + (last.end - last.start) - Date.now() + 3000 : 0;
      timer = window.setTimeout(load, Math.min(3600000, delay > 0 ? Math.max(delay, 3000) : 60000));
    }
    function resume() {
      if (document.hidden || !navigator.onLine) {
        controller.abort();
        setPage(undefined);
        window.clearTimeout(timer);
        return;
      }
      setAttempt((x) => x + 1);
    }
    window.addEventListener("online", resume);
    window.addEventListener("offline", resume);
    document.addEventListener("visibilitychange", resume);
    if (!document.hidden) void load();
    return () => {
      window.removeEventListener("online", resume);
      window.removeEventListener("offline", resume);
      document.removeEventListener("visibilitychange", resume);
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [store, resource, displayOnly, enabled, keepPreview, id, revision, calendar, timeframe, first, key, attempt]);
  return {
    bars: enabled && page?.key === key ? page.bars : undefined,
    previous: (enabled && page?.key === key ? page.previous : undefined) ?? range ?? preview,
    empty: enabled && page?.key === key && !page.failed && !page.bars.length,
    failed: enabled && page?.key === key && page.failed,
    retry: () => setAttempt((n) => n + 1),
  };
}
