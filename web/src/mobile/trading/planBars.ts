import { useTradingEnvironment } from "./environment";
import { useContext, useEffect, useState } from "react";
export {readBars,readBarsWith} from "./barsReader";
import type { CaptureSource } from "./trading";
import type { PlanBar as Bar } from "./PlanCandleChart";

import { SnapshotContext, useTradingSnapshot, type TradingSnapshotStore } from "./tradingSnapshots";
export function chartKey(account: string, source: CaptureSource, frame: string) {
  return JSON.stringify(["chart", account, source.composite_id, source.revision_id, source.calendar, frame]);
}
export async function latestBars(
  store: TradingSnapshotStore,
  key: string,
  source: CaptureSource,
  frame: string,
  compact = false,
  readBars:typeof import("./barsReader").readBars,
  at:number,
) {
  const count = compact ? 96 : 512;
  const bars = await store.request(key + ":" + count, (signal) =>
    readBars({ ...source, timeframe: frame }, at, signal, count),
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
  const { readBars, now: businessNow, revision: clockRevision } = useTradingEnvironment();
  const scope = useContext(SnapshotContext);
  const resource = snapshot && !clockRevision && scope?.account && source ? chartKey(scope.account, source, timeframe) : "";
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
        let before = businessNow();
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
              ? await latestBars(store, resource, source, timeframe, displayOnly && !first,readBars,businessNow())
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
      const delay = last ? last.end + (last.end - last.start) - businessNow() + 3000 : 0;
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
  }, [clockRevision,store, resource, displayOnly, enabled, keepPreview, id, revision, calendar, timeframe, first, key, attempt]);
  return {
    bars: enabled && page?.key === key ? page.bars : undefined,
    previous: (enabled && page?.key === key ? page.previous : undefined) ?? range ?? preview,
    empty: enabled && page?.key === key && !page.failed && !page.bars.length,
    failed: enabled && page?.key === key && page.failed,
    retry: () => setAttempt((n) => n + 1),
  };
}
