import { logEvent } from "./logs";
import {
  memo,
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ArrowUpDown,
  ChevronDown,
  Activity,
  RefreshCw,
  SlidersHorizontal,
  WifiOff,
  Pin,
  Bell,
  BellPlus,
  ChartCandlestick,
  Info,
  FolderInput,
  CircleMinus,
} from "lucide-react";
import { api } from "../api";
import type { MarketTransportState } from "../advanced/providerSubscriptions";
import {
  profileActive,
  readSnapshot,
  writeSnapshot,
  type Profile,
} from "./cache";
import { type MobileMarket, seriesIdentity } from "./market";
import {
  sparklineExpires,
  sparklineLoader,
  sparklinePaths,
  sparklineScale,
  sparklineWithQuote,
  mergeSparkline,
  sparklineNeedsRecheck,
  type Sparkline,
} from "./sparklines";
import FitText from "./FitText";
import { snapshotWriter } from "./snapshotWriter";
import SymbolInfo from "./SymbolInfo";
import { HeaderIconButton } from "./components/HeaderIconButton";
import { SymbolAddButton } from "./SymbolSearch";
import {
  SymbolSearchFilterButton,
  useSymbolSearchFilters,
} from "./SymbolSearchFilters";
import { PULL_THRESHOLD, usePullRefresh } from "./usePullRefresh";
import { formatWatchPrice, watchPriceParts, supportsPips } from "./quoteFormat";
import {
  allSymbols,
  saveWatchlists,
  watchContent,
  watchPreference,
  type WatchList,
  type WatchPreference,
} from "./watchlists";
import MobileSheet from "./MobileSheet";
import { readRuleSpan } from "./alertRules";
import { watchDescription } from "./watchIdentity";
import WatchManage, { Transfer } from "./WatchManage";
import { WatchOverlaysProvider, MobileFullPage } from "./WatchOverlays";
import { Button } from "./components/ui/button";
import DataPage from "./DataPage";
import { MobileEmpty, MobileLoading } from "./MobileState";

type Meta = { key?: string; symbol?: string; source?: string; asset?: string };
function withMeta(q?: Quote, m?: Meta): Quote | undefined {
  if (q?.v?.short_name || !m?.symbol) return q;
  return {
    n: q?.n || "",
    s: q?.s || "waiting",
    v: { ...q?.v, short_name: m.symbol, exchange: m.source },
  };
}
type Quote = {
  n: string;
  s: string;
  v: Record<string, any>;
  snapshot?: { revision_id?: string };
  [key: string]: any;
};
const code = (ticker: string, quote?: Quote) => {
  if (quote?.v?.short_name) return quote.v.short_name;
  const fallback = ticker.replace(/^MW[PHC]:/, "");
  // Opaque dataset IDs are not readable symbols; keep the row stable until metadata arrives.
  return /(?:^|:)[a-f0-9-]{32,64}$/i.test(fallback)
    ? quote && quote.s !== "ok"
      ? "暂不可用"
      : "读取中…"
    : fallback;
};
function compactIdentity(ticker: string, quote?: Quote) {
  const value = quote?.v;
  const parts = String(value?.description_base || value?.description || "")
    .split(" · ")
    .map((part) => part.trim());
  const kindAt = parts.findIndex((part) => ["原生", "自建"].includes(part));
  const identity = seriesIdentity(ticker);
  const kind = (
    {
      provider: "原生",
      history: "自建",
      managed: "自建",
      composite: "自建",
    } as Record<string, string>
  )[identity.series_kind];
  const custom = identity.series_kind !== "provider";
  const source =
    (kindAt >= 0
      ? parts.slice(kindAt + 1).find((part) => part !== "实时接续")
      : value?.exchange) || "来源待确认";
  // Continuations show the historical supplier here; details retain both sources.
  const historicalSource = source
    .replace(/^历史[：:]\s*/, "")
    .split(/\s*→\s*实时[：:]/)[0]
    .trim();
  const aliases: Record<string, string> = {
    BINANCE: "Binance",
    "BINANCE SPOT": "Binance",
    "YAHOO FINANCE": "Yahoo",
    YAHOO: "Yahoo",
  };
  const provider = custom
    ? (
        {
          DUKASCOPY: "Dukas",
          "OANDA PRACTICE": "OANDA",
          "OANDA LIVE": "OANDA",
          "FXCM DEMO": "FXCM",
          "FXCM REAL": "FXCM",
        } as Record<string, string>
      )[historicalSource.toUpperCase()] ||
      aliases[historicalSource.toUpperCase()] ||
      historicalSource
    : aliases[source.toUpperCase()] || source;
  return {
    custom,
    provider,
    name:
      kindAt > 0
        ? parts
            .slice(parts[0] === code(ticker, quote) ? 1 : 0, kindAt)
            .join(" · ")
        : "",
    series: [kind, source].filter(Boolean).join(" · "),
  };
}
function Spark({
  item,
  instrument,
  online,
  state,
  quote,
}: {
  item?: Sparkline;
  instrument: string;
  online: boolean;
  state?: "loading" | "error";
  quote?: Quote;
}) {
  const gradient = useId();
  const container = useRef<HTMLSpanElement>(null);
  const [width, setWidth] = useState(200);
  useLayoutEffect(() => {
    const element = container.current;
    if (!element) return;
    const measure = () =>
      setWidth(Math.max(1, Math.round(element.getBoundingClientRect().width)));
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const current = useMemo(
    () =>
      item && sparklineExpires(item) > Date.now()
        ? sparklineWithQuote(item, quote)
        : undefined,
    [item, quote],
  );
  const previousSession = current?.session?.previous;
  const blueSession = previousSession || current?.display_state === "closed";
  const reference =
    current?.previous_close_price == null
      ? undefined
      : Number(current.previous_close_price);
  const paths = useMemo(
    () =>
      current ? sparklinePaths(current, width, 50, reference, instrument) : [],
    [current, width, reference, instrument],
  );
  const scale = current
    ? sparklineScale(current, 50, reference, instrument)
    : undefined;
  const referenceY = scale?.referenceY;
  if (!current || !paths.length) {
    const label = !online
      ? "离线无缓存"
      : state === "loading"
        ? "加载中"
        : current?.preparation_error
          ? "历史补取失败"
          : state === "error"
            ? "加载失败"
            : current?.status === "unavailable"
              ? "走势不可用"
              : current
                ? "暂无日内数据"
                : "等待走势";
    return (
      <span
        ref={container}
        className="mobile-spark mobile-spark-empty"
        data-state={!online ? "offline" : state || current?.status || "waiting"}
        title={current?.preparation_error || current?.reason || label}
        aria-label={label}
      >
        <Activity aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }
  const cached = !online || state === "error";
  return (
    <span
      ref={container}
      className="mobile-spark"
      data-cached={cached || undefined}
      data-previous-session={blueSession || undefined}
      title={
        previousSession
          ? `${current.session!.date} · 历史走势${current.ticker.startsWith("MWH:") ? " · 所选固定版本" : "，收到本日行情后自动切换"}`
          : current.display_state === "closed"
            ? `${current.session?.date} · 常规交易时段已结束`
            : undefined
      }
    >
      <svg
        viewBox={`0 0 ${width} 50`}
        preserveAspectRatio="none"
        aria-label={
          current.session?.previous
            ? `${current.session.date} 历史走势${cached ? " · 缓存" : ""}${scale?.referenceOutside ? " · 昨收参考价在曲线显示范围外" : ""}`
            : cached
              ? `离线或刷新失败，显示缓存走势${scale?.referenceOutside ? " · 昨收参考价在曲线显示范围外" : ""}`
              : `${current.display_state === "closed" ? "常规交易时段已结束" : current.display_state === "unknown" ? "日内走势 · 交易时段未确认" : current.reason || "当前窗口日内走势"}${scale?.referenceOutside ? " · 昨收参考价在曲线显示范围外" : ""}`
        }
      >
        <defs>
          <linearGradient
            id={gradient}
            x1="0"
            y1="0"
            x2="0"
            y2="50"
            gradientUnits="userSpaceOnUse"
          >
            <stop
              offset="0"
              stopColor="currentColor"
              className="mobile-spark-fill-top"
            />
            <stop
              offset="55%"
              stopColor="currentColor"
              className="mobile-spark-fill-middle"
            />
            <stop offset="100%" stopColor="currentColor" stopOpacity="0" />
          </linearGradient>
        </defs>
        {referenceY !== undefined && (
          <line
            className={`mobile-spark-previous-close${scale?.referenceOutside ? " mobile-spark-reference-outside" : ""}`}
            x1="0"
            x2={width}
            y1={referenceY}
            y2={referenceY}
            vectorEffect="non-scaling-stroke"
          >
            <title>
              {`${current.session?.date || "展示日"} 的昨收 ${reference}`}
              {scale?.referenceOutside ? " · 参考价在曲线显示范围外" : ""}
            </title>
          </line>
        )}
        {current.reference_times?.map((at) => (
          <line
            key={at}
            x1={
              ((at - current.window_start) /
                (current.window_end - current.window_start)) *
              width
            }
            x2={
              ((at - current.window_start) /
                (current.window_end - current.window_start)) *
              width
            }
            y1="0"
            y2="50"
            stroke="currentColor"
            opacity=".12"
            vectorEffect="non-scaling-stroke"
          />
        ))}
        {paths.map((path, i) => (
          <g key={i}>
            <path d={path.area} fill={`url(#${gradient})`} />
            <path
              d={path.line}
              stroke="currentColor"
              strokeWidth="1.35"
              strokeOpacity=".72"
              strokeLinejoin="round"
              strokeLinecap="round"
              fill="none"
              vectorEffect="non-scaling-stroke"
            />
            {!cached && !blueSession && i === paths.length - 1 && quote && (
              <circle
                cx={path.end[0]}
                cy={path.end[1]}
                r="2.2"
                fill="currentColor"
              />
            )}
          </g>
        ))}
      </svg>
      {current.display_state === "historical" && (
        <small className="mobile-spark-history-date">
          历史 · {current.session?.date}
        </small>
      )}
      {cached && <small className="mobile-spark-caption">缓存</small>}
    </span>
  );
}

const WatchRow = memo(function WatchRow({
  ticker,
  quote,
  item,
  sparkState,
  online,
  foreground,
  aligned,
  connected,
  open,
  quick,
  pinned,
  alert,
  meta,
}: {
  quick(id: string): void;
  pinned: boolean;
  alert: boolean;
  meta?: Meta;
  ticker: string;
  quote?: Quote;
  item?: Sparkline;
  sparkState?: "loading" | "error";
  online: boolean;
  foreground: boolean;
  aligned: boolean;
  connected: boolean;
  open(ticker: string): void;
}) {
  const press = useRef<{ x: number; y: number; timer: number } | null>(null);
  const suppress = useRef(false);
  const cancel = () => {
    if (press.current) clearTimeout(press.current.timer);
    press.current = null;
  };
  useEffect(() => cancel, []);
  const menu = () => {
    cancel();
    suppress.current = true;
    quick(ticker);
  };
  const value = quote?.v,
    price = value?.lp,
    change = value?.chp;
  const stale =
    !online ||
    !connected ||
    !aligned ||
    quote?.s !== "ok" ||
    (value?.fetch_status && value.fetch_status !== "ok");
  const revision = quote?.snapshot?.revision_id;
  const readable = withMeta(quote, meta);
  const identity = compactIdentity(ticker, readable);
  const displayCode = code(ticker, readable);
  const displayPrice = formatWatchPrice(
    price,
    meta?.asset &&
      ["equity", "etf"].includes(meta.asset) &&
      price >= 1 &&
      (value?.display_precision == null || value.display_precision === 8)
      ? 2
      : value?.display_precision,
    displayCode,
  );
  const priceParts = supportsPips(displayCode)
    ? watchPriceParts(displayPrice)
    : { prefix: displayPrice, focus: "", tail: "" };
  const displayChange =
    typeof change === "number"
      ? `${change >= 0 ? "+" : ""}${change.toFixed(2)}%`
      : "—";
  return (
    <Button
      variant="plain"
      key={ticker}
      data-ticker={ticker}
      data-unresolved={displayCode === "读取中…" || undefined}
      data-delayed={
        (typeof value?.delay_seconds === "number" && value.delay_seconds > 0) ||
        undefined
      }
      title={value?.description}
      className={`mobile-watch-row ${stale ? "stale" : ""} ${typeof change === "number" ? (change >= 0 ? "positive" : "negative") : ""}`}
      aria-keyshortcuts="Shift+F10"
      aria-description="长按或按 Shift+F10 打开快捷操作"
      onPointerDown={(e) => {
        cancel();
        suppress.current = false;
        if (e.button === 0 && e.isPrimary)
          press.current = {
            x: e.clientX,
            y: e.clientY,
            timer: window.setTimeout(menu, 460),
          };
      }}
      onPointerMove={(e) => {
        const p = press.current;
        if (p && Math.hypot(e.clientX - p.x, e.clientY - p.y) > 8) {
          cancel();
          suppress.current = true;
        }
      }}
      onTouchMove={(e) => {
        const t = e.touches[0],
          p = press.current;
        if (
          p &&
          (e.touches.length !== 1 ||
            Math.hypot(t.clientX - p.x, t.clientY - p.y) > 8)
        ) {
          cancel();
          suppress.current = true;
        }
      }}
      onPointerUp={cancel}
      onPointerCancel={cancel}
      onPointerLeave={cancel}
      onContextMenu={(e) => {
        e.preventDefault();
        if (!suppress.current) menu();
      }}
      onKeyDown={(e) => {
        if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
          e.preventDefault();
          menu();
        }
      }}
      onClick={(e) => {
        if (!suppress.current || !e.detail) open(ticker);
      }}
    >
      <SymbolInfo
        marks={
          <>
            {pinned && <Pin aria-label="已置顶" />}
            {alert && <Bell aria-label="已有告警" />}
          </>
        }
        compact
        code={displayCode}
        name={identity.name}
        source={identity.provider}
        sourceDescription={identity.series}
        custom={identity.custom}
      />
      <Spark
        instrument={displayCode}
        online={online}
        quote={!stale && foreground ? quote : undefined}
        state={sparkState}
        item={
          item?.status !== "unavailable" &&
          revision &&
          item?.revision?.composite_revision_id !== revision
            ? undefined
            : item
        }
      />
      <span className="mobile-watch-price">
        <strong
          aria-label={
            typeof change === "number"
              ? `涨跌幅 ${change.toFixed(2)}%`
              : "涨跌幅暂无"
          }
          className={
            typeof change !== "number" ? "" : change >= 0 ? "up" : "down"
          }
        >
          <FitText numeric text={displayChange} />
        </strong>
        <small
          className="mobile-watch-last-price"
          title={typeof price === "number" ? String(price) : undefined}
        >
          <FitText numeric text={displayPrice}>
            {priceParts.prefix}
            <b className="mobile-price-pips">{priceParts.focus}</b>
            {priceParts.tail && <sup>{priceParts.tail}</sup>}
          </FitText>
        </small>
        {typeof value?.delay_seconds === "number" &&
          value.delay_seconds > 0 && (
            <small className="mobile-watch-delay">
              延迟{Math.ceil(value.delay_seconds / 60)}分
            </small>
          )}
      </span>
    </Button>
  );
});

export default function WatchPage({
  profile,
  online,
  connection,
  visible,
  open,
  createAlert,
  reconnect,
  report,
  firstSymbol,
}: {
  profile: Profile;
  online: boolean;
  connection?: MobileMarket;
  visible: boolean;
  open(ticker: string): void;
  createAlert(ticker: string): void;
  reconnect(): void;
  report(message: string): void;
  firstSymbol?(ticker: string): void;
}) {
  const [preference, setPreference] = useState<WatchPreference>(),
    [loaded, setLoaded] = useState(false);
  const [group, setGroup] = useState("");
  const [sheet, setSheet] = useState<"groups" | "manage" | null>(null);
  const [busy, setBusy] = useState(false);
  const [baseline, freeze] = useState<WatchPreference>();
  const [hydrated, setHydrated] = useState(false);
  const [attempt, retry] = useState(0);
  const [saveError, setSaveError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [saving, setSaving] = useState(false);
  const [searching, setSearching] = useState(false);
  const searchFilters = useSymbolSearchFilters();
  const afterSheetClose = useRef<(() => void) | undefined>(undefined);
  const finishSheetClose = () => {
    const next = afterSheetClose.current;
    afterSheetClose.current = undefined;
    next?.();
  };
  const [refreshSerial, setRefreshSerial] = useState(0),
    [refreshing, setRefreshing] = useState(false);
  const pullVersion = useRef(0);
  const finishPull = (version: number) => {
    if (version === pullVersion.current) setRefreshing(false);
  };
  const [quotes, setQuotes] = useState<Record<string, Quote>>({}),
    [sparks, setSparks] = useState<Record<string, Sparkline>>({});
  const [sparkStates, setSparkStates] = useState<
    Record<string, "loading" | "error">
  >({});
  const [aligned, setAligned] = useState<Set<string>>(new Set());
  const [transport, setTransport] = useState<MarketTransportState>();
  const [foreground, setForeground] = useState(!document.hidden),
    [visibleRows, setVisibleRows] = useState<string[]>([]);
  const scrollPositions = useRef<Record<string, number>>({});
  const scrollTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const list = useRef<HTMLDivElement>(null),
    epoch = useRef(0),
    quotesEpoch = useRef(0);
  const content = watchContent(preference);
  const [pins, pin] = useState<string[]>([]);
  const [bells, mark] = useState(new Set<string>());
  const [metadata, setMeta] = useState<Record<string, Meta>>({});
  const [quick, showQuick] = useState("");
  const [detail, showDetail] = useState("");
  const [transfer, setTransfer] = useState<{
    ids: string[];
    move: boolean;
    scope: string;
  }>();
  const fullPage =
    visible && Boolean(searching || sheet === "manage" || detail);
  const homeVisible = visible && !fullPage;
  const allKey = useMemo(
    () => JSON.stringify(allSymbols(watchContent(preference))),
    [preference],
  );
  useEffect(() => {
    if (!visible || !online || !allSymbols(content).length) return;
    const controller = new AbortController();
    const members = allSymbols(content);
    void api<Record<string, Meta>>(
      "/market-data/watch-identities",
      { symbols: members.slice(0, 1) },
      controller.signal,
    )
      .then((data) => {
        if (controller.signal.aborted || !data) return;
        setMeta(data);
        void writeSnapshot(profile, "watch-meta-v1", data).catch(() => {});
      })
      .catch(() => {});
    if (members.some((id) => id.startsWith("MWC:")))
      void readRuleSpan(Infinity, controller.signal, "active")
        .then(({ items }) => {
          if (controller.signal.aborted) return;
          const active = items.filter(
            (r) =>
              r.status === "active" &&
              r.config.series_kind === "composite" &&
              (!r.config.expires_at || r.config.expires_at > Date.now()),
          );
          mark(new Set(active.map((r) => "MWC:" + r.config.instrument)));
        })
        .catch(() => {});
    return () => controller.abort();
  }, [allKey, visible, online, refreshSerial]);
  const [sorting, setSorting] = useState(false);
  const [mode, setMode] = useState(0);
  const [rank, setRank] = useState<string[]>([]);
  const [sortRun, setSortRun] = useState(0);
  const tabs = useRef<HTMLDivElement>(null);
  const groups = [
    { id: "", title: "全部", symbols: allSymbols(content) },
    ...content.lists,
  ];
  const choose = (id: string) => {
    setGroup(id);
    void writeSnapshot(profile, "watch-group", id).catch(() =>
      report("分组选择未记住"),
    );
  };
  useLayoutEffect(() => {
    const el = tabs.current?.querySelector<HTMLElement>("[aria-pressed=true]");
    if (el && visible)
      el.scrollIntoView({ block: "nearest", inline: "nearest" });
  }, [group, visible, preference]);
  const swipe = useRef<{ x: number; y: number } | null>(null);
  const manual = useMemo(
    () =>
      group
        ? content.lists.find((row) => row.id === group)?.symbols || []
        : allSymbols(content),
    [preference, group],
  );
  const manualKey = JSON.stringify(manual);
  useEffect(() => {
    setRank([]);
    if (!mode || !visible || !online) return;
    const controller = new AbortController();
    const values = Object.fromEntries(
      [...aligned].map((id) => [id, currentQuotes.current[id]]),
    );
    async function sort() {
      if (online && connection)
        for (let start = 0; start < manual.length; start += 100) {
          try {
            const rows = await api<Quote[]>(
              "/market-data/quotes",
              {
                symbols: manual.slice(start, start + 100),
                client: connection.client,
                snapshot_only: true,
              },
              controller.signal,
            );
            for (const row of rows) values[row.n] = row;
          } catch {
            if (controller.signal.aborted) return;
          }
        }
      const score = (id: string) => {
        const q = values[id],
          change = q?.v?.chp;
        return q?.s !== "ok" ||
          !Number.isFinite(change) ||
          (q.v.fetch_status && q.v.fetch_status !== "ok")
          ? -Infinity
          : mode === 3
            ? Math.abs(change)
            : mode === 2
              ? -change
              : change;
      };
      if (!controller.signal.aborted)
        setRank([...manual].sort((a, b) => score(b) - score(a)));
    }
    void sort();
    return () => controller.abort();
  }, [
    manualKey,
    group,
    mode,
    sortRun,
    refreshSerial,
    visible,
    online,
    connection,
  ]);
  const symbols = useMemo(() => {
    const order = new Map(rank.map((id, i) => [id, i]));
    const pinned = new Set(pins);
    return !pins.length && (!mode || !rank.length)
      ? manual
      : [...manual].sort(
          (a, b) =>
            Number(pinned.has(b)) - Number(pinned.has(a)) ||
            (mode
              ? (order.get(a) ?? Infinity) - (order.get(b) ?? Infinity)
              : 0),
        );
  }, [manual, rank, mode, pins]);
  const rowKey = JSON.stringify(visibleRows),
    symbolsKey = JSON.stringify(symbols);
  useEffect(() => {
    if (hydrated) firstSymbol?.(symbols[0] || "");
  }, [hydrated, symbols[0], firstSymbol]);
  const currentQuotes = useRef(quotes);
  const openRef = useRef(open);
  openRef.current = open;
  const openTicker = useCallback(
    (ticker: string) => openRef.current(ticker),
    [],
  );
  const quoteWriter = useMemo(
    () => snapshotWriter<Record<string, Quote>>(profile, "watch-quotes"),
    [profile.origin, profile.subject, profile.generation],
  );
  useEffect(() => {
    const flush = () => {
      if (document.hidden) void quoteWriter.flush();
    };
    const pagehide = () => {
      void quoteWriter.flush();
    };
    document.addEventListener("visibilitychange", flush);
    addEventListener("pagehide", pagehide);
    return () => {
      document.removeEventListener("visibilitychange", flush);
      removeEventListener("pagehide", pagehide);
      void quoteWriter.flush();
    };
  }, [quoteWriter]);
  useLayoutEffect(() => {
    if (homeVisible) setQuotes(currentQuotes.current);
  }, [homeVisible]);
  const sparkReload = useRef<(() => void) | undefined>(undefined);
  const pageVisible = useRef(visible);
  pageVisible.current = homeVisible;
  const lastSparkTrigger = useRef(0);
  const preparedHistory = useMemo(
    () => new Map<string, number>(),
    [profile.origin, profile.subject],
  );
  const currentSparks = useRef(sparks);
  currentSparks.current = sparks;
  const refresh = useCallback(
    async (signal?: AbortSignal) => {
      const generation = ++epoch.current;
      setLoadError("");
      const row = watchPreference(
        await api<WatchPreference[]>(
          "/advanced-charts/preferences",
          undefined,
          signal,
        ),
      );
      if (generation !== epoch.current || signal?.aborted) return;
      if (!profileActive(profile)) return false;
      setPreference(row);
      setLoaded(true);
      await writeSnapshot(profile, "watchlists", row || null).catch(() =>
        report("自选快照未能写入本机"),
      );
    },
    [profile.origin, profile.subject, report],
  );
  const requestRefresh = () => {
    if (!online || refreshing) return;
    const version = ++pullVersion.current;
    setRefreshing(true);
    preparedHistory.clear();
    void refresh()
      .then(() => {
        if (version !== pullVersion.current) return;
        setRefreshSerial(version);
        if (!visibleRows.length) setRefreshing(false);
      })
      .catch((error) => {
        if (version !== pullVersion.current) return;
        setRefreshing(false);
        report(String(error));
      });
  };
  const pullDistance = usePullRefresh(
    list,
    visible && online && foreground && !sheet && !searching,
    refreshing,
    requestRefresh,
  );
  useEffect(() => {
    if (!visible || !online || !foreground) {
      ++pullVersion.current;
      setRefreshing(false);
    }
  }, [visible, online, foreground]);
  useEffect(() => {
    let active = true;
    void Promise.all([
      readSnapshot<WatchPreference | null>(profile, "watchlists"),
      readSnapshot<string>(profile, "watch-group"),
      readSnapshot<Record<string, Quote>>(profile, "watch-quotes"),
      readSnapshot<Record<string, Sparkline>>(profile, "watch-sparklines"),
      readSnapshot<Record<string, number>>(profile, "watch-scroll"),
      readSnapshot<string[]>(profile, "watch-pins-v1"),
      readSnapshot<Record<string, Meta>>(profile, "watch-meta-v1"),
    ])
      .then(([saved, selection, quote, spark, scroll, pinned, meta]) => {
        if (!active) return;
        if (saved) {
          setPreference(saved.value || undefined);
          setLoaded(true);
        }
        pin(pinned?.value || []);
        setMeta(meta?.value || {});
        scrollPositions.current = scroll?.value || {};
        setGroup(selection?.value || "");
        currentQuotes.current = quote?.value || {};
        setQuotes(currentQuotes.current);
        setSparks(
          Object.fromEntries(
            Object.entries(spark?.value || {}).filter(
              ([, value]) => sparklineExpires(value) > Date.now(),
            ),
          ),
        );
      })
      .catch(() => report("自选本机缓存暂不可用"))
      .finally(() => {
        if (active) setHydrated(true);
      });
    return () => {
      active = false;
      ++epoch.current;
    };
  }, [profile.origin, profile.subject, report]);
  useLayoutEffect(() => {
    if (hydrated && loaded && visible && list.current)
      list.current.scrollTop = scrollPositions.current[group] || 0;
  }, [hydrated, loaded, visible, group, symbolsKey]);
  useEffect(
    () => () => {
      clearTimeout(scrollTimer.current);
      if (profileActive(profile))
        void writeSnapshot(
          profile,
          "watch-scroll",
          scrollPositions.current,
        ).catch(() => {});
    },
    [profile],
  );
  useEffect(() => {
    if (!hydrated || !online || !visible || !foreground || sheet) return;
    const controller = new AbortController();
    void refresh(controller.signal).catch((error) => {
      if (!controller.signal.aborted) {
        setLoadError(String(error));
        report(String(error));
      }
    });
    return () => {
      controller.abort();
      ++epoch.current;
    };
  }, [hydrated, online, visible, foreground, refresh]);
  useEffect(() => {
    const change = () => setForeground(!document.hidden);
    document.addEventListener("visibilitychange", change);
    return () => document.removeEventListener("visibilitychange", change);
  }, []);
  useEffect(
    () =>
      connection?.observe((value) =>
        setTransport((previous) => {
          const clock = (state?: MarketTransportState) =>
            Math.floor(
              Math.max(state?.messageAt || 0, state?.heartbeatAt || 0) / 1000,
            );
          return previous?.state === value.state &&
            previous.openedAt === value.openedAt &&
            clock(previous) === clock(value)
            ? previous
            : value;
        }),
      ),
    [connection],
  );
  useEffect(() => {
    const boundary = Math.min(...Object.values(sparks).map(sparklineExpires));
    if (!Number.isFinite(boundary)) return;
    const timer = setTimeout(
      () =>
        setSparks((previous) =>
          Object.fromEntries(
            Object.entries(previous).filter(
              ([, item]) => sparklineExpires(item) > Date.now(),
            ),
          ),
        ),
      Math.min(86400000, Math.max(1, boundary - Date.now())),
    );
    return () => clearTimeout(timer);
  }, [sparks]);
  useEffect(() => {
    const changed = (event: Event) => {
      if (
        event instanceof CustomEvent &&
        event.detail?.origin === "watch-management"
      )
        return;
      if (online && !sheet)
        void refresh().catch((error) => report(String(error)));
    };
    addEventListener("mw-mobile-watchlists-changed", changed);
    return () => removeEventListener("mw-mobile-watchlists-changed", changed);
  }, [online, sheet, refresh, report]);
  useEffect(() => {
    if (
      loaded &&
      group &&
      (content.lists.length < 2 ||
        !content.lists.some((row) => row.id === group))
    )
      choose("");
  }, [loaded, preference, group]);
  useEffect(() => {
    if (!visible || !list.current) {
      // Keep the last viewport's quote subscriptions across app navigation.
      // Watchlist edits may still remove symbols while this page is hidden.
      setVisibleRows((previous) =>
        previous.filter((ticker) => symbols.includes(ticker)),
      );
      return;
    }
    let active = true;
    const shown = new Set<string>();
    const observer = new IntersectionObserver(
      (entries) => {
        if (!active) return;
        for (const entry of entries) {
          const ticker = (entry.target as HTMLElement).dataset.ticker!;
          if (entry.isIntersecting) shown.add(ticker);
          else shown.delete(ticker);
        }
        setVisibleRows(symbols.filter((ticker) => shown.has(ticker)));
      },
      { root: list.current, rootMargin: "120px" },
    );
    list.current
      .querySelectorAll("[data-ticker]")
      .forEach((row) => observer.observe(row));
    return () => {
      active = false;
      observer.disconnect();
    };
  }, [visible, symbolsKey]);
  useEffect(() => {
    setAligned(new Set());
    if (!online || !foreground || !connection || !visibleRows.length) return;
    const generation = ++quotesEpoch.current,
      controller = new AbortController();
    const subscriptions = visibleRows
      .filter((ticker) => !/^(MWP:)?(?:AKSHARE|TENCENT):/.test(ticker))
      .map((ticker) => ({
        client: connection.client,
        listener: crypto.randomUUID(),
        generation: 1,
        sequence: 0,
        kind: "quotes",
        query: { ...seriesIdentity(ticker), timeframe: "M1", limit: 2 },
      }));
    const received = new Set<string>();
    let frame: number | undefined;
    let ready = false,
      hasOpened = false,
      openedAt: number | null = null,
      snapshotEpoch = 0;
    let snapshot: AbortController | undefined;
    const update = (rows: Quote[], streamed = false) => {
      if (generation !== quotesEpoch.current || controller.signal.aborted)
        return;
      const next = { ...currentQuotes.current };
      for (const row of rows) {
        if (!visibleRows.includes(row.n)) continue;
        const previous = next[row.n];
        const clock = (quote: Quote | undefined) =>
          quote?.v?.read_at ??
          quote?.v?.quote_time ??
          quote?.v?.data_end ??
          quote?.v?.data_start;
        const at = clock(row),
          before = clock(previous);
        const ordered = Number.isFinite(at) && Number.isFinite(before);
        if (
          (ordered && at < before) ||
          (!streamed && received.has(row.n) && !(ordered && at > before))
        )
          continue;
        if (streamed) received.add(row.n);
        next[row.n] = row;
      }
      currentQuotes.current = next;
      if (pageVisible.current && frame === undefined)
        frame = requestAnimationFrame(() => {
          frame = undefined;
          if (!controller.signal.aborted && pageVisible.current)
            setQuotes(currentQuotes.current);
        });
      if (
        Date.now() - lastSparkTrigger.current >= 10000 &&
        rows.some((row) =>
          sparklineNeedsRecheck(currentSparks.current[row.n], row),
        )
      ) {
        lastSparkTrigger.current = Date.now();
        sparkReload.current?.();
      }
      if (ready)
        setAligned((previous) =>
          rows.every((row) => previous.has(row.n))
            ? previous
            : new Set([...previous, ...rows.map((row) => row.n)]),
        );
      quoteWriter.stage(next);
    };
    const loadSnapshot = () => {
      snapshot?.abort();
      const request = (snapshot = new AbortController()),
        token = ++snapshotEpoch;
      // The SSE worker owns refresh. Native snapshots must not wait on suppliers.
      // The few sources without quote subscriptions retain their existing read path.
      const streams = visibleRows.filter(
        (ticker) => !/^(MWP:)?(?:AKSHARE|TENCENT):/.test(ticker),
      );
      const polled = visibleRows.filter((ticker) => !streams.includes(ticker));
      for (const [symbols, snapshotOnly] of [
        [streams, true],
        [polled, false],
      ] as const) {
        if (!symbols.length) continue;
        void api<Quote[]>(
          "/market-data/quotes",
          { symbols, client: connection.client, snapshot_only: snapshotOnly },
          request.signal,
        )
          .then((rows) => {
            if (!request.signal.aborted && token === snapshotEpoch)
              update(rows);
          })
          .catch((error) => {
            if (!request.signal.aborted && !controller.signal.aborted)
              report(String(error));
          });
      }
    };
    loadSnapshot();
    const stopObserving = connection.observe((state) => {
      if (state.state !== "open") {
        ready = false;
        openedAt = null;
        snapshot?.abort();
        ++snapshotEpoch;
        setAligned(new Set());
      } else if (!ready || openedAt !== state.openedAt) {
        const recovering = hasOpened;
        hasOpened = true;
        ready = true;
        openedAt = state.openedAt;
        received.clear();
        setAligned(new Set());
        loadSnapshot();
        // Refill the entire curve after a transport outage. A live tail alone
        // cannot replace the missing observations between two visits.
        if (recovering && pageVisible.current) sparkReload.current?.();
      }
    });
    for (const args of subscriptions)
      void connection
        .subscribe(args, (event) => {
          if (event.type !== "quotes" || !ready) return;
          const ticker = visibleRows.find(
            (value) =>
              seriesIdentity(value).instrument === args.query.instrument &&
              seriesIdentity(value).series_kind === args.query.series_kind,
          )!;
          update(
            (event.quotes || []).map((row) => ({ ...row, n: ticker })),
            true,
          );
        })
        .catch((error) => report(String(error)));
    return () => {
      ++quotesEpoch.current;
      if (frame !== undefined) cancelAnimationFrame(frame);
      controller.abort();
      snapshot?.abort();
      stopObserving();
      for (const args of subscriptions)
        void connection.unsubscribe(args).catch(() => {});
    };
  }, [
    online,
    foreground,
    connection,
    rowKey,
    refreshSerial,
    quoteWriter,
    profile.origin,
    profile.subject,
    report,
  ]);
  useEffect(() => {
    if (!online || !homeVisible || !foreground || !visibleRows.length) return;
    let timer: ReturnType<typeof setTimeout> | undefined,
      active = true;
    const schedule = () => {
      clearTimeout(timer);
      const boundary = Math.min(
        ...visibleRows.map((ticker) =>
          currentSparks.current[ticker]
            ? Math.min(
                sparklineExpires(currentSparks.current[ticker]),
                currentSparks.current[ticker].next_check_at ?? Infinity,
              )
            : Infinity,
        ),
      );
      timer = setTimeout(
        load,
        boundary > Date.now() ? Math.min(60000, boundary - Date.now()) : 60000,
      );
    };
    const loader = sparklineLoader(
      async (items, signal) => {
        setSparkStates((previous) => ({
          ...previous,
          ...Object.fromEntries(
            items.map((item) => [item.ticker, "loading" as const]),
          ),
        }));
        try {
          const response = await api(
            "/market-data/sparklines",
            { items },
            signal,
          );
          if (active && !signal.aborted)
            setSparkStates((previous) => {
              const next = { ...previous };
              for (const item of items) delete next[item.ticker];
              return next;
            });
          return response;
        } catch (error) {
          if (active && !signal.aborted)
            setSparkStates((previous) => ({
              ...previous,
              ...Object.fromEntries(
                items.map((item) => [item.ticker, "error" as const]),
              ),
            }));
          throw error;
        }
      },
      (items) => {
        if (!active) return;
        const next = { ...currentSparks.current };
        for (const item of items) {
          const quoteRevision =
            currentQuotes.current[item.ticker]?.snapshot?.revision_id;
          if (
            item.status !== "unavailable" &&
            quoteRevision &&
            item.revision?.composite_revision_id !== quoteRevision
          )
            continue;
          next[item.ticker] = mergeSparkline(next[item.ticker], item);
        }
        for (const [ticker, item] of Object.entries(next))
          if (sparklineExpires(item) <= Date.now()) delete next[ticker];
        currentSparks.current = next;
        setSparks(next);
        void writeSnapshot(profile, "watch-sparklines", next).catch(() => {});
        // Preparation may discover an earlier closing boundary after the
        // observation timer was scheduled; update that existing timer.
        if (timer !== undefined) schedule();
      },
      () => {
        /* Keep existing curves on history failures; periodic refresh retries. */
      },
      {
        prepared: preparedHistory,
        request: (ticker, signal) =>
          api("/market-data/sparklines/prepare", { ticker }, signal),
      },
    );
    const load = () => {
      clearTimeout(timer);
      timer = undefined;
      // Expire old curves before a new request, even when that request fails.
      setSparks((previous) =>
        Object.fromEntries(
          Object.entries(previous).filter(
            ([, item]) => sparklineExpires(item) > Date.now(),
          ),
        ),
      );
      void loader.load(
        visibleRows.map((ticker) => ({
          ticker,
          ...(currentQuotes.current[ticker]?.snapshot?.revision_id
            ? {
                composite_revision_id:
                  currentQuotes.current[ticker].snapshot!.revision_id,
              }
            : {}),
        })),
        () => {
          if (!active) return;
          finishPull(refreshSerial);
          // Start the next observation interval now; history preparation has
          // its own bounded queue and must not delay visible freshness.
          schedule();
        },
      );
    };
    sparkReload.current = load;
    void load();
    return () => {
      sparkReload.current = undefined;
      active = false;
      clearTimeout(timer);
      loader.cancel();
    };
  }, [
    online,
    homeVisible,
    foreground,
    rowKey,
    profile.origin,
    profile.subject,
    preparedHistory,
    refreshSerial,
    report,
  ]);
  async function save(lists: WatchList[]) {
    if (busy || !online) return false;
    setBusy(true);
    setSaveError("");

    try {
      const row = await saveWatchlists(api, baseline, lists);
      const retained = new Set(allSymbols(watchContent(row)));
      const remaining = pins.filter((id) => retained.has(id));
      if (profileActive(profile) && remaining.length !== pins.length) {
        pin(remaining);
        void writeSnapshot(profile, "watch-pins-v1", remaining).catch(() =>
          report("置顶未能记住"),
        );
      }
      if (!profileActive(profile)) return false;
      ++epoch.current;
      setPreference(row);

      await writeSnapshot(profile, "watchlists", row).catch(() =>
        report("服务器已保存，本机快照未更新"),
      );
      if (profileActive(profile))
        dispatchEvent(
          new CustomEvent("mw-mobile-watchlists-changed", {
            detail: { origin: "watch-management" },
          }),
        );
      return true;
    } catch (error) {
      setSaveError(String(error));
      report(String(error));
      return false;
    } finally {
      setBusy(false);
    }
  }
  // Keep the URL stable. Browser back and Android back both dismiss the top
  // child first, including a confirmation above a dirty management draft.

  useEffect(() => {
    if (!fullPage) return;
    const path = location.href;
    const key = "watchChild";
    function reserve() {
      if (!history.state?.[key])
        history.pushState({ ...history.state, [key]: true }, "", path);
    }
    reserve();
    const back = () => {
      if (location.href !== path || history.state?.[key]) return;
      reserve();
      window.dispatchEvent(new Event("mw-mobile-back", { cancelable: true }));
    };
    window.addEventListener("popstate", back);
    return () => {
      window.removeEventListener("popstate", back);
      if (location.href === path && history.state?.[key]) history.back();
    };
  }, [fullPage]);
  const sortButton = (
    <HeaderIconButton
      icon={ArrowUpDown}
      label="临时排序"
      active={!!mode}
      onClick={() => setSorting(true)}
    />
  );
  const label = (id: string) => {
    const value = withMeta(quotes[id], metadata[id]),
      identity = compactIdentity(id, value),
      text = code(id, value);
    return {
      code: text,
      alert: bells.has(id),
      source: [
        watchDescription(text, identity.name),
        identity.custom ? "自建" : "原生",
        identity.provider,
      ]
        .filter(Boolean)
        .join(" · "),
      ready: !["读取中…", "暂不可用"].includes(text),
    };
  };
  const cacheStatus =
    loaded &&
    (!online
      ? "手机离线 · 当前显示上次数据"
      : loadError
        ? "刷新失败 · 已保留上次自选"
        : "");
  return (
    <section hidden={!visible} className="mobile-watch mobile-controls">
      <WatchOverlaysProvider>
        <header className="mobile-watch-title">
          <strong>自选</strong>
          <div className="mobile-header-actions">
            {content.lists.length <= 1 && sortButton}
            <HeaderIconButton
              icon={SlidersHorizontal}
              label="管理自选"
              disabled={!loaded}
              onClick={() => {
                setSaveError("");
                freeze(preference);
                setSheet("manage");
              }}
            />
            <SymbolAddButton
              label="添加自选"
              expanded={searching}
              onClick={() => setSearching(true)}
            />
          </div>
        </header>
        {content.lists.length > 1 && (
          <div className="wa-bar">
            <div ref={tabs} className="wa-tabs">
              {groups.map((row) => (
                <Button
                  key={row.id}
                  variant="plain"
                  aria-pressed={group === row.id}
                  onClick={() => choose(row.id)}
                >
                  <span>{row.title}</span>
                  <small>{row.symbols.length}</small>
                </Button>
              ))}
            </div>
            {content.lists.length > 3 && (
              <HeaderIconButton
                icon={ChevronDown}
                label="选择自选分组"
                onClick={() => setSheet("groups")}
              />
            )}
            {sortButton}
          </div>
        )}
        <MobileSheet
          title="临时排序"
          open={sorting}
          close={() => setSorting(false)}
        >
          <div className="wa-card">
            {["手动顺序", "涨幅优先", "跌幅优先", "涨跌幅绝对值"].map(
              (title, i) => (
                <Button
                  key={title}
                  variant="plain"
                  aria-pressed={mode === i}
                  onClick={() => {
                    setMode(i);
                    setSortRun((n) => n + 1);
                    setSorting(false);
                  }}
                >
                  {title}
                </Button>
              ),
            )}
          </div>
        </MobileSheet>
        {cacheStatus && (
          <div className="mobile-watch-status" role="status">
            <WifiOff aria-hidden="true" />
            <span>{cacheStatus}</span>
          </div>
        )}
        <div
          className="mobile-pull-refresh"
          style={{ height: refreshing ? PULL_THRESHOLD : pullDistance }}
          aria-live="polite"
          data-refreshing={refreshing || undefined}
          data-pulling={(pullDistance > 0 && !refreshing) || undefined}
        >
          {(refreshing || pullDistance > 8) && (
            <>
              <RefreshCw
                aria-hidden="true"
                style={
                  refreshing
                    ? undefined
                    : { transform: `rotate(${pullDistance * 3}deg)` }
                }
              />
              <span>
                {refreshing
                  ? "正在刷新…"
                  : pullDistance >= PULL_THRESHOLD
                    ? "松开刷新"
                    : "下拉刷新"}
              </span>
            </>
          )}
        </div>
        <div
          ref={list}
          onTouchStart={(e) => {
            const t = e.touches[0];
            swipe.current =
              e.touches.length === 1 &&
              t.clientX > 24 &&
              t.clientX < innerWidth - 24
                ? { x: t.clientX, y: t.clientY }
                : null;
          }}
          onTouchMove={(e) => {
            if (
              e.touches.length > 1 ||
              (swipe.current &&
                Math.abs(e.touches[0].clientY - swipe.current.y) > 32)
            )
              swipe.current = null;
          }}
          onTouchCancel={() => (swipe.current = null)}
          onTouchEnd={(e) => {
            const start = swipe.current;
            swipe.current = null;
            if (!start || content.lists.length < 2) return;
            const dx = e.changedTouches[0].clientX - start.x;
            if (
              Math.abs(dx) < 50 ||
              Math.abs(dx) <
                Math.abs(e.changedTouches[0].clientY - start.y) * 1.5
            )
              return;
            const next =
              groups[
                groups.findIndex((row) => row.id === group) - Math.sign(dx)
              ];
            if (next) choose(next.id);
          }}
          className="mobile-watch-list"
          onScroll={(event) => {
            if (!hydrated || !visible) return;
            scrollPositions.current[group] = event.currentTarget.scrollTop;
            clearTimeout(scrollTimer.current);
            scrollTimer.current = setTimeout(() => {
              void writeSnapshot(
                profile,
                "watch-scroll",
                scrollPositions.current,
              ).catch(() => {});
            }, 150);
          }}
        >
          {!loaded ? (
            online && !loadError ? (
              <MobileLoading rows={9} label="正在读取自选…" />
            ) : (
              <MobileEmpty
                offline
                title="暂无本地数据"
                action={
                  (loadError || !online) && (
                    <Button
                      variant="plain"
                      onClick={() =>
                        !online
                          ? reconnect()
                          : void refresh().catch((error) => {
                              setLoadError(String(error));
                              report(String(error));
                            })
                      }
                    >
                      重试
                    </Button>
                  )
                }
              >
                连接恢复后自动读取。
              </MobileEmpty>
            )
          ) : !symbols.length ? (
            <MobileEmpty
              title="还没有关注品种"
              action={
                <Button
                  variant="plain"
                  className="primary"
                  onClick={() => setSearching(true)}
                >
                  搜索品种
                </Button>
              }
            >
              按需选择品种，建立自己的行情清单。
            </MobileEmpty>
          ) : null}
          {symbols.map((ticker) => (
            <WatchRow
              key={ticker}
              ticker={ticker}
              quote={quotes[ticker]}
              meta={metadata[ticker]}
              quick={showQuick}
              pinned={pins.includes(ticker)}
              alert={bells.has(ticker)}
              item={sparks[ticker]}
              sparkState={sparkStates[ticker]}
              online={online}
              foreground={foreground}
              aligned={aligned.has(ticker)}
              connected={transport?.state === "open"}
              open={openTicker}
            />
          ))}
        </div>
        <MobileFullPage
          dismissible={!saving}
          open={searching}
          title="添加自选"
          headerActions={<SymbolSearchFilterButton state={searchFilters} />}
          close={() => setSearching(false)}
          onClosed={() => {
            searchFilters.reset();
            finishSheetClose();
          }}
        >
          <DataPage
            profile={profile}
            online={online}
            visible={searching && visible}
            setSaving={setSaving}
            searchMode
            searchFilters={searchFilters}
            watchKeys={metadata}
            initialGroup={group || content.lists[0]?.id}
            report={report}
            open={(ticker) => {
              afterSheetClose.current = () => open(ticker);
              setSearching(false);
            }}
          />
        </MobileFullPage>
        <MobileSheet
          open={!!quick}
          title={label(quick).code}
          description={label(quick).source}
          close={() => showQuick("")}
          onClosed={finishSheetClose}
        >
          <div className="wa-card">
            <Button
              variant="plain"
              onClick={() => {
                afterSheetClose.current = () => openTicker(quick);
                showQuick("");
              }}
            >
              <ChartCandlestick />
              查看图表
            </Button>
            <Button
              variant="plain"
              disabled={
                !online || !quick.startsWith("MWC:") || !label(quick).ready
              }
              onClick={() => {
                afterSheetClose.current = () => createAlert(quick);
                showQuick("");
              }}
            >
              <BellPlus />
              创建告警
              {!quick.startsWith("MWC:") && <small>仅支持组合行情</small>}
            </Button>
            <Button
              variant="plain"
              onClick={() => {
                afterSheetClose.current = () => showDetail(quick);
                showQuick("");
              }}
            >
              <Info />
              品种详情
            </Button>
          </div>
          <div className="wa-card">
            <Button
              variant="plain"
              onClick={() => {
                const next = pins.includes(quick)
                  ? pins.filter((id) => id !== quick)
                  : [...pins, quick];
                void writeSnapshot(profile, "watch-pins-v1", next)
                  .then(() => {
                    pin(next);
                    showQuick("");
                  })
                  .catch(() => report("置顶未能记住"));
              }}
            >
              <Pin />
              {pins.includes(quick) ? "取消置顶" : "置顶"}
              <small>本机</small>
            </Button>
            {[true, false].map((move) => (
              <Button
                key={String(move)}
                className={move ? "" : "wa-danger"}
                variant="plain"
                disabled={
                  !online ||
                  busy ||
                  !label(quick).ready ||
                  (move && content.lists.length < 2)
                }
                onClick={() => {
                  setSaveError("");
                  freeze(preference);
                  afterSheetClose.current = () =>
                    setTransfer({ ids: [quick], move, scope: group });
                  showQuick("");
                }}
              >
                {move ? (
                  <>
                    <FolderInput />
                    移动分组
                  </>
                ) : (
                  <>
                    <CircleMinus />
                    移除自选
                  </>
                )}
              </Button>
            ))}
          </div>
        </MobileSheet>
        {detail && (
          <DataPage
            profile={profile}
            visible={visible}
            online={online}
            report={report}
            open={openTicker}
            watchKeys={metadata}
            initialDetail={{
              watchReadAt:
                quotes[detail]?.v?.quote_time || quotes[detail]?.v?.read_at,
              ticker: detail,
              symbol: label(detail).code,
              description: label(detail).source,
              source: compactIdentity(detail, quotes[detail]).provider,
            }}
            searchMode
            detailClosed={() => showDetail("")}
          />
        )}
        {transfer && (
          <Transfer
            key={attempt}
            action={transfer}
            scope={transfer.scope}
            lists={watchContent(baseline).lists}
            busy={busy}
            label={label}
            error={saveError}
            close={() => setTransfer(undefined)}
            apply={(next) => {
              void save(next).then((ok) => {
                if (ok) setTransfer(undefined);
                else retry((n) => n + 1);
              });
            }}
          />
        )}
        {sheet === "groups" && (
          <MobileSheet title="自选分组" close={() => setSheet(null)}>
            <div className="wa-card">
              {groups.map((g) => (
                <Button
                  key={g.id}
                  variant="plain"
                  aria-pressed={group === g.id}
                  onClick={() => {
                    choose(g.id);
                    setSheet(null);
                  }}
                >
                  {g.title} · {g.symbols.length}
                </Button>
              ))}
            </div>
          </MobileSheet>
        )}
        {sheet === "manage" && (
          <WatchManage
            initial={watchContent(baseline).lists}
            group={group}
            label={label}
            online={online}
            busy={busy}
            error={saveError}
            save={save}
            close={() => setSheet(null)}
            reload={() => {
              setSheet(null);
              void refresh().catch((e) => report(String(e)));
            }}
          />
        )}
      </WatchOverlaysProvider>
    </section>
  );
}
