import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../../api";
import type { Profile } from "../cache";
import { mobileChartHistory } from "../chartHistory";
import { chartTiming } from "../chartTimings";
import type { MarketEvent, MobileMarket } from "../market";
import { chartDisplayBatches } from "mw-chart:composite-display-batches";
import {
  barTime,
  checkPage,
  mergeBars,
  resolutions,
  source,
  type Meta,
  type Page,
} from "./model";
import type { AlertChartTarget } from "../alertChartTarget";

type Feed = {
  key: string;
  page?: Page;
  meta?: Meta;
  stale?: boolean;
  error?: string;
  loading?: boolean;
  fallback?: string;
};
export function useFeed(
  profile: Profile,
  connection: MobileMarket,
  symbol: string,
  frame: string,
  active: boolean,
  target: AlertChartTarget | undefined,
  report: (s: string) => void,
) {
  const key = JSON.stringify([
    profile.origin,
    profile.subject,
    profile.generation,
    symbol,
    frame,
    target?.token,
  ]);
  const [feed, setFeed] = useState<Feed>({ key });
  const [attempt, retry] = useState(0);
  const more = useRef<(until?: number) => Promise<void>>(async () => {});
  const settled = useRef<Promise<void>>(Promise.resolve());
  const timing = useRef<ReturnType<typeof chartTiming> | undefined>(undefined);
  const [foreground, setForeground] = useState(!document.hidden);
  useEffect(() => {
    const changed = () => setForeground(!document.hidden);
    document.addEventListener("visibilitychange", changed);
    return () => document.removeEventListener("visibilitychange", changed);
  }, []);
  useEffect(() => {
    if (!active || !foreground) {
      // Never enable trading or bind studies to a cached frame on resume.
      setFeed((last) => (last.stale ? last : { ...last, stale: true }));
      return;
    }
    const keep = feed.key === key ? feed.page : undefined;
    const q = source(symbol, frame),
      composite = q.series_kind === "composite",
      controller = new AbortController(),
      signal = controller.signal;
    const current = () => !signal.aborted;
    let page: Page | undefined,
      meta: Meta | undefined,
      timer: ReturnType<typeof setTimeout> | undefined,
      loading = false,
      sequence = 0,
      epoch: unknown,
      connected = false,
      registered = false,
      disconnected = false;
    const listener = "light-" + crypto.randomUUID(),
      generation = 1;
    const clock = (timing.current = chartTiming(
      profile,
      symbol,
      resolutions[frame],
    ));
    const change = (values: Partial<Feed>) => {
      if (current())
        setFeed((last) => ({
          ...(last.key === key ? last : { key }),
          ...values,
        }));
    };
    const restart = () => {
      if (current()) {
        change({ stale: true });
        retry((n) => n + 1);
      }
    };
    const fail = (err: unknown) => {
      if (current()) {
        report(errorMessage(err));
        change({ error: errorMessage(err), stale: true, loading: false });
        clock.finish("failed");
      }
    };
    const history = mobileChartHistory(profile, (_, err) => {
      if (err) fail(err);
      else void load();
    });
    const fetchPage = async (before?: number) => {
      const query = {
        ...q,
        limit: 512,
        published: q.series_kind !== "provider",
        ...(before ? { before } : {}),
        ...(composite && (target?.compositeRevision || page?.revision_id)
          ? {
              composite_revision_id:
                target?.compositeRevision || page?.revision_id,
            }
          : {}),
        ...(before && page?.input_revision != null && composite
          ? { input_revision: page.input_revision }
          : {}),
      };
      const request = () => api<Page>("/charts/data", query, signal);
      const result =
        target || (keep && !before)
          ? await request()
          : ((await history.read(
              { ...query, mobile_first_screen: !before, mobile_history: true },
              request,
            )) as Page);
      checkPage(q, result, before ? page : undefined);
      if (
        meta?.calendar &&
        result.calendar &&
        meta.calendar !== result.calendar
      )
        throw Error("行情日历已变更");
      if (
        (target?.compositeRevision &&
          result.revision_id !== target.compositeRevision) ||
        (target?.historyVersion &&
          result.history_version_id !== target.historyVersion)
      )
        throw Error("原行情版本不可用");
      return result;
    };
    const batches = chartDisplayBatches({
      accept(_, event: MarketEvent) {
        if (
          !current() ||
          disconnected ||
          !page ||
          !event.bars?.length ||
          event.as_of < (page.as_of ?? 0)
        )
          return;
        if (event.listener !== listener) return;
        if (
          (event.revision_id && event.revision_id !== page.revision_id) ||
          event.bars.some(
            (b: Page["bars"][number]) =>
              b.composite_revision_id &&
              b.composite_revision_id !== page?.revision_id,
          )
        ) {
          restart();
          return;
        }
        checkPage(q, { ...event, bars: event.bars }, page);
        if (
          event.initial_input_revision != null &&
          page.input_revision != null &&
          event.initial_input_revision !== page.input_revision
        ) {
          restart();
          return;
        }
        if (
          event.bars.some(
            (b: Page["bars"][number]) =>
              b.start < page!.bars.at(-1)!.start &&
              !page!.bars.some((prev) => prev.start === b.start),
          )
        ) {
          restart();
          return;
        }
        const bars = mergeBars(page.bars, event.bars);
        page = {
          ...page,
          bars,
          as_of: event.as_of ?? page.as_of,
          display_snapshot_id: event.display_snapshot_id,
          provider_snapshot_id: event.provider_snapshot_id,
        };
        change({ page, error: undefined, stale: false });
        if (q.series_kind === "provider" && event.provider_acceptance?.length) {
          const starts = new Set(
            event.bars.map((b: { start: number }) => b.start),
          );
          const receipts = event.provider_acceptance.filter(
            (r: { start: number }) => starts.has(r.start),
          );
          requestAnimationFrame(() => {
            if (current() && receipts.length)
              void connection
                .accept({
                  listener,
                  generation,
                  result_epoch: event.result_epoch,
                  sequence: event.sequence,
                  provider_acceptance: receipts,
                })
                .catch(fail);
          });
        }
      },
      async settle() {
        await new Promise<void>((resolve) =>
          requestAnimationFrame(() => resolve()),
        );
        // Coalesce bursts while the indicator read settles. Bare candles
        // retain their frame-rate path.
        await settled.current;
      },
      report(_, error, reload) {
        if (error && current()) {
          report(error.message);
          if (reload) restart();
        }
      },
    });
    function receive(event: MarketEvent) {
      if (
        !current() ||
        event.listener !== listener ||
        event.generation !== generation
      )
        return;
      if (
        epoch != null &&
        event.result_epoch != null &&
        event.result_epoch !== epoch
      ) {
        restart();
        return;
      }
      epoch = event.result_epoch ?? epoch;
      if (!Number.isSafeInteger(event.sequence) || event.sequence <= sequence)
        return;
      sequence = event.sequence;
      if (event.type === "reset" || event.indicator_correction) {
        restart();
        return;
      }
      if (event.type === "bars" && disconnected) {
        restart();
        return;
      }
      if (event.type === "bars")
        batches.enqueue(key, connection, event, current);
      if (
        event.type === "error" ||
        (event.type === "status" &&
          (event.error ||
            event.status?.connection_error ||
            event.status?.error))
      ) {
        disconnected = true;
        change({ stale: true });
        return;
      }
      if (event.type === "status" && !event.error && disconnected) restart();
    }
    async function load(prefetched?: Page) {
      try {
        if (!current()) return;
        if (!prefetched) clock.mark("行情请求");
        const p = prefetched ?? (await fetchPage());
        if (!current()) return;
        if (!prefetched) clock.mark("行情返回");
        if (p.pending?.length && !p.bars.length) {
          timer = setTimeout(() => void load(), 1800);
          return;
        }
        if (!p.bars.length) throw Error("暂无可显示的行情");
        if (p.mobile_cached) {
          change({ page: keep ?? p, meta, stale: true });
          clock.mark("缓存画面");
          return;
        }
        page = p;
        if (keep && keep.bars[0]?.start < p.bars[0].start && p.has_more) {
          // Re-read the visible prefix under the new snapshot before replacing the old view.
          for (
            let i = 0;
            i < 100 && page.has_more && keep.bars[0].start < page.bars[0].start;
            i++
          ) {
            const first = page.bars[0].start;
            const older = await fetchPage(page.next_before ?? first);
            if (!current()) return;
            if (!older.bars.length || older.bars[0].start >= first) break;
            page = {
              ...page,
              bars: mergeBars(page.bars, older.bars, true),
              has_more: older.has_more,
              next_before: older.next_before,
            };
          }
        }
        const tail = p.bars.at(-1)!;
        change({ page, meta, stale: false, error: undefined });
        if (
          q.series_kind === "history" ||
          target?.compositeRevision ||
          meta?.realtime_enabled === false
        )
          return;
        if (composite) await connection.established(q.instrument);
        if (!current()) return;
        registered = true;
        await connection.subscribe(
          {
            listener,
            generation,
            kind: "bars",
            query: {
              ...q,
              ...(q.series_kind === "managed"
                ? { published: true, dataset_start: p.bars[0].start }
                : {}),
            },
            history_accepted: true,
            history_plot_width: Math.max(1, innerWidth - 70),
            history_bar_spacing: 6,
            cursor: barTime(tail),
            sequence: 0,
            loaded_after: page.bars[0].start,
            loaded_before: tail.start,
            observed_at: p.as_of || 0,
            history_revision: p.history_check?.next_revision ?? null,
            history_tail_revision: p.history_check?.next_tail_revision ?? null,
            binding: p.revision_id ?? null,
            initial_input_revision: p.input_revision ?? null,
            display_snapshot_id: p.display_snapshot_id ?? null,
            provider_acceptance: (p.provider_acceptance || []).filter((r) =>
              p.bars.some((b) => b.start === r.start),
            ),
            historical: false,
          },
          receive,
        );
      } catch (e) {
        fail(e);
      }
    }
    more.current = async (until) => {
      if (!page || page.has_more === false || loading || !current()) return;
      loading = true;
      change({ loading: true });
      try {
        for (let n = 0; n < 100 && current() && page?.has_more !== false; n++) {
          const first = page.bars[0].start;
          if (until != null && first <= until) break;
          const p = await fetchPage(page.next_before ?? first);
          if (!current()) return;
          if (!p.bars.length) {
            if (p.pending?.length) throw Error("历史行情仍在准备");
            page = { ...page, has_more: false };
            change({ page });
            break;
          }
          if (p.bars[0].start >= first) throw Error("历史行情未向前推进");
          checkPage(q, p, page);
          page = {
            ...page,
            bars: mergeBars(page.bars, p.bars, true),
            has_more: p.has_more,
            next_before: p.next_before,
          };
          change({ page, error: undefined });
          if (until == null) break;
        }
      } catch (e) {
        fail(e);
      } finally {
        loading = false;
        change({ loading: false });
      }
    };
    const stop = connection.observe((state) => {
      if (state.state === "error" && registered) {
        disconnected = true;
        change({ stale: true });
      }
      if (state.state !== "open") {
        if (connected && registered) {
          disconnected = true;
          connected = false;
          change({ stale: true });
        }
        return;
      }
      if (!connected && registered && disconnected) restart();
      connected = true;
    });
    change({
      stale: true,
      error: undefined,
      fallback: undefined,
      loading: false,
    });
    // Revalidate the previous view in parallel with metadata on resume.
    // Neither response may publish data before the other has been checked.
    const prefetch = async () => {
      clock.mark("行情请求");
      const result = await fetchPage();
      if (current()) clock.mark("行情返回");
      return result;
    };
    void Promise.all([
      api<Meta>("/market-data/resolve", q, signal),
      history.load(),
      keep && feed.meta?.frames?.includes(frame) ? prefetch() : undefined,
    ])
      .then(([value, , prefetched]) => {
        if (!current()) return;
        meta = value;
        if (
          !["history", "composite", "provider", "managed"].includes(
            q.series_kind,
          ) ||
          (value.series_kind && value.series_kind !== q.series_kind)
        ) {
          change({ meta, fallback: "此行情来源请使用专业图表" });
          return;
        }
        if (meta.composite_id && meta.composite_id !== q.instrument)
          throw Error("行情来源已变更");
        change({ meta });
        if (
          Array.isArray(meta.frames) &&
          meta.frames.length &&
          !meta.frames.includes(frame)
        ) {
          change({ fallback: "该周期暂不可用" });
          return;
        }
        clock.mark("配置");
        if (
          prefetched?.calendar &&
          meta.calendar &&
          prefetched.calendar !== meta.calendar
        )
          throw Error("行情日历已变更");
        return load(prefetched);
      })
      .catch(fail);
    return () => {
      controller.abort();
      clock.finish("superseded");
      clearTimeout(timer);
      stop();
      batches.dispose();
      history.dispose();
      if (registered)
        void connection
          .unsubscribe({ listener, generation })
          .catch((e) => report(errorMessage(e)));
    };
  }, [key, attempt, connection, active, foreground]);
  const value: Feed = feed.key === key ? feed : { key };
  return {
    ...value,
    foreground,
    stale: !active || !foreground || value.stale,
    retry: () => retry((n) => n + 1),
    older: (until?: number) => more.current(until),
    settled,
    timing,
  };
}
