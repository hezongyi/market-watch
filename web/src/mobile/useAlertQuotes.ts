import { useEffect, useRef, useState, type RefObject } from "react";
import { api } from "../api";
import type { AlertRow } from "../advanced/chartAlerts";
import type { MobileMarket } from "./market";
import { fixedPrice } from "./alertDistance";

export type RuleQuote = {
  n: string;
  s: string;
  v?: Record<string, any>;
  snapshot?: Record<string, any>;
};
export const ruleTicker = (row: AlertRow) =>
  ({ composite: "MWC:", provider: "MWP:", managed: "" })[
    row.config.series_kind
  ] + row.config.instrument;
export function quoteClock(row?: RuleQuote) {
  return (
    row?.snapshot?.observed_at ??
    row?.v?.quote_time ??
    row?.v?.observed_at ??
    row?.v?.data_end ??
    row?.v?.data_start
  );
}
export function quoteMatches(row: AlertRow, quote: RuleQuote) {
  if (quote.n !== ruleTicker(row)) return false;
  if (row.config.series_kind !== "composite") return true;
  const expected = row.market_identity?.target_identity as
    Record<string, unknown> | undefined;
  const actual = quote.snapshot?.source_identity || quote.v?.source_identity;
  return (
    !!expected &&
    !!actual &&
    Object.entries(expected).every(
      ([key, value]) => JSON.stringify(actual[key]) === JSON.stringify(value),
    )
  );
}
// Price time and status observation time are independent. A source can fall
// back to an older confirmed close while reporting a newer loss of readiness.
export function mergeRuleQuote(
  previous: RuleQuote | undefined,
  incoming: RuleQuote,
) {
  if (!previous) return incoming;
  const read =
    incoming.v?.read_at ?? incoming.snapshot?.read_at ?? quoteClock(incoming);
  const priorRead =
    previous.v?.read_at ?? previous.snapshot?.read_at ?? quoteClock(previous);
  if (Number.isFinite(read) && Number.isFinite(priorRead) && read < priorRead)
    return previous;
  const at = quoteClock(incoming),
    priorAt = quoteClock(previous);
  const sameSource =
    JSON.stringify(
      incoming.snapshot?.source_identity ?? incoming.v?.source_identity,
    ) ===
    JSON.stringify(
      previous.snapshot?.source_identity ?? previous.v?.source_identity,
    );
  if (
    sameSource &&
    Number.isFinite(at) &&
    Number.isFinite(priorAt) &&
    at < priorAt
  ) {
    return {
      ...incoming,
      snapshot: {
        ...incoming.snapshot,
        price: previous.snapshot?.price ?? previous.v?.lp,
        observed_at: priorAt,
      },
      v: {
        ...incoming.v,
        lp: previous.v?.lp,
        quote_time: priorAt,
        observed_at: priorAt,
      },
    };
  }
  return incoming;
}
export function quoteFresh(
  quote: RuleQuote | undefined,
  connected: boolean,
  now: number,
) {
  const value = quote?.v,
    at = quoteClock(quote);
  const closed =
    value?.market_session === "closed" ||
    quote?.snapshot?.market_session === "closed";
  return !!(
    connected &&
    quote?.s === "ok" &&
    value?.fetch_status === "ok" &&
    !closed &&
    (value?.price_type === "sampled_bid"
      ? value?.quote_ready === true
      : (value?.candle_ready ?? quote?.snapshot?.candle_ready) === true) &&
    (quote?.snapshot?.price ?? value?.lp) != null &&
    Number.isFinite(Number(quote?.snapshot?.price ?? value?.lp)) &&
    Number.isFinite(at) &&
    now - at < 60_000 &&
    now - at > -10_000 &&
    ["sampled_bid", "sampled_candle_close"].includes(value?.price_type)
  );
}

export function useAlertQuotes(
  rows: AlertRow[],
  root: RefObject<HTMLDivElement | null>,
  active: boolean,
  online: boolean,
  connection: MobileMarket | undefined,
  report: (message: string) => void,
) {
  const [visible, setVisible] = useState<string[]>([]),
    [quotes, setQuotes] = useState<Record<string, RuleQuote>>({}),
    [connected, setConnected] = useState(false),
    [aligned, setAligned] = useState<Set<string>>(new Set());
  const current = useRef(quotes);
  current.current = quotes;
  const rowsKey = rows
    .map(
      (row) =>
        `${row.id}:${row.status}:${ruleTicker(row)}:${fixedPrice(row.config)}`,
    )
    .join("|");
  useEffect(() => {
    if (!active || !root.current) {
      setVisible([]);
      return;
    }
    const shown = new Set<HTMLElement>();
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const node = entry.target as HTMLElement;
          if (entry.isIntersecting) shown.add(node);
          else shown.delete(node);
        }
        // Multiple rules can share a ticker; use elements to avoid one exiting row
        // unsubscribing the same ticker still visible in another rule.
        const visibleTickers = new Set<string>();
        for (const node of shown) visibleTickers.add(node.dataset.ruleTicker!);
        setVisible([...visibleTickers].sort());
      },
      {
        root: root.current.closest("[data-slot=carousel-content]") || null,
        rootMargin: "120px",
      },
    );
    root.current
      .querySelectorAll<HTMLElement>("[data-rule-ticker]")
      .forEach((node) => observer.observe(node));
    return () => observer.disconnect();
  }, [rowsKey, active, root]);
  const key = visible.join("|");
  useEffect(() => {
    setConnected(false);
    setAligned(new Set());
    if (!active || !online || !connection || !visible.length) return;
    const wanted = rows.filter(
      (row) =>
        row.status === "active" &&
        fixedPrice(row.config) &&
        visible.includes(ruleTicker(row)),
    );
    const tickers = [...new Set(wanted.map(ruleTicker))];
    if (!tickers.length) return;
    const controller = new AbortController(),
      listeners: any[] = [];
    let opened = false,
      loadEpoch = 0;
    const update = (items: RuleQuote[]) => {
      if (controller.signal.aborted) return;
      const next = { ...current.current };
      for (const item of items) {
        if (!tickers.includes(item.n)) continue;
        next[item.n] = mergeRuleQuote(next[item.n], item);
      }
      current.current = next;
      setQuotes(next);
      if (opened)
        setAligned((old) => new Set([...old, ...items.map((item) => item.n)]));
    };
    const load = async () => {
      const epoch = ++loadEpoch;
      try {
        const value = await api<RuleQuote[]>(
          "/market-data/quotes",
          { symbols: tickers, client: connection.client },
          AbortSignal.any([controller.signal, AbortSignal.timeout(15000)]),
        );
        if (epoch === loadEpoch) update(value);
      } catch (error) {
        if (!controller.signal.aborted) report(String(error));
      }
    };
    const observe = connection.observe((state) => {
      const fresh = state.state === "open";
      setConnected(fresh);
      if (fresh && !opened) {
        void load();
      }
      opened = fresh;
      if (!fresh) {
        ++loadEpoch;
        setAligned(new Set());
      }
    });
    void load();
    for (const ticker of tickers) {
      const row = wanted.find((row) => ruleTicker(row) === ticker)!;
      const args = {
        client: connection.client,
        listener: crypto.randomUUID(),
        generation: 1,
        sequence: 0,
        kind: "quotes",
        query: {
          instrument: row.config.instrument,
          series_kind: row.config.series_kind,
          timeframe: "M1",
          limit: 2,
        },
      };
      listeners.push(args);
      void connection
        .subscribe(args, (event) => {
          if (event.type === "quotes" && opened)
            update(
              (event.quotes || []).map((quote) => ({ ...quote, n: ticker })),
            );
        })
        .catch((error) => {
          if (!controller.signal.aborted) report(String(error));
        });
    }
    return () => {
      controller.abort();
      observe();
      for (const args of listeners)
        void connection.unsubscribe(args).catch(() => {});
    };
  }, [key, rowsKey, active, online, connection]);
  return { quotes, connected, aligned };
}
