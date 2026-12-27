import {
  ChartHelp,
  FrameBar,
  useChartFrames,
  EntryLevels,
  distance,
  intervals,
  type EntrySpec,
  type ViewRequest,
  type Focus,
} from "./EntryChartTools";
import { Component, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Maximize,
  ChevronLeft,
  ChevronRight,
  Crosshair,
  LocateFixed,
  Minus,
  Plus,
  Waypoints,
} from "lucide-react";
import { MobileFullPage, useOverlayActive } from "../WatchOverlays";
import { displayLocalTime, displayOffset } from "../displayTime";
import type { CaptureSource, ExitLinePoint } from "./trading";
import PlanCandleChart, { type PlanBar } from "./PlanCandleChart";
import { readBars } from "./planBars";
import { displayDecimal } from "./format";
import { decimalPlaces } from "./directOpenSizing";
import {
  selectableBar,
  refreshEntryWindow,
  signature,
  tickPrice,
  validBars,
  type Cursor,
  type Level,
  type PriceAction,
  type ApplyPick,
} from "./chartData";
import CandleSurface, { type Commands } from "./CandleSurface";
import "./trade-chart.css";
import "./entry-chart-tools.css";

type Props = {
  entry?: EntrySpec;
  retry?: () => void;
  symbol: string;
  frame: string;
  side?: string;
  source?: CaptureSource;
  bars: PlanBar[];
  tick?: string;
  levels: Level[];
  points?: ExitLinePoint[];
  info?: ReactNode;
  actions?: PriceAction[];
  online: boolean;
  referencePrice?: number;
  close: () => void;
  apply?: ApplyPick;
  editLine?: () => void;
  fallback?: ReactNode;
  context: string;
  caption?: string;
};
export class ChartBoundary extends Component<{
  children: ReactNode;
  fallback: ReactNode;
  onFailure?: () => void;
}> {
  state = { failed: false };
  static getDerivedStateFromError() {
    return { failed: true };
  }
  componentDidCatch() {
    this.props.onFailure?.();
  }
  render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}
export function ChartCredit() {
  return (
    <small className="trade-credit">
      <a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer">
        TradingView Lightweight Charts™
      </a>{" "}
      © 2025 TradingView, Inc.
    </small>
  );
}
export default function TradeChartPage(p: Props) {
  const [open, setOpen] = useState(true);
  const handoff = useRef(false);
  const context = useRef(p.context);
  const valid = context.current === p.context;
  return (
    <MobileFullPage
      title={
        p.entry
          ? p.symbol
          : p.symbol +
            " · " +
            p.frame +
            (p.side === "buy" ? "  多" : p.side === "sell" ? "  空" : "")
      }
      open={open}
      close={() => setOpen(false)}
      onClosed={() => {
        p.close();
        if (valid && handoff.current) p.editLine?.();
      }}
      headerActions={
        <>
          {p.entry && p.side && (
            <span className="entry-side" data-side={p.side}>
              {p.side === "buy" ? "多" : "空"}
            </span>
          )}
          {valid && p.editLine ? (
            <button
              type="button"
              className="trade-edit"
              onClick={() => {
                handoff.current = true;
                setOpen(false);
              }}
            >
              <Waypoints size={17} />
              编辑锚点
            </button>
          ) : undefined}
          {p.entry && valid && <ChartHelp />}
        </>
      }
    >
      {valid ? (
        <ChartBody {...p} close={() => setOpen(false)} />
      ) : (
        <div className="trade-view">交易信息已变化，请返回重新查看</div>
      )}
    </MobileFullPage>
  );
}
const fields = [
  ["open", "开"],
  ["high", "高"],
  ["low", "低"],
  ["close", "收"],
] as const;
function ChartBody(p: Props) {
  const active = useOverlayActive();
  const [history, setHistory] = useState<PlanBar[]>([]);
  const [loaded, setLoaded] = useState(p.bars);
  const [cursor, setCursor] = useState<Cursor>();
  const [mode, setMode] = useState<(typeof fields)[number][0]>();
  const [hidden, setHidden] = useState("");
  const [failed, setFailed] = useState(false);
  const [olderState, status] = useState<"idle" | "loading" | "end" | "error">("idle");
  const controller = useRef<AbortController | null>(null);
  const [warn, warning] = useState("");
  const controls = useRef<Commands | undefined>(undefined);
  const applied = useRef(false);
  useEffect(() => {
    if (p.bars.length) setLoaded(p.bars);
  }, [p.bars]);
  const [view, setView] = useState<{
    frame: string;
    page?: PlanBar[];
    sequence: number;
    focus?: number;
    historical?: boolean;
  }>({ frame: p.frame, sequence: 0 });
  const [waiting, setWaiting] = useState("");
  const [retryView, setRetry] = useState<ViewRequest>();
  const [manual, setManual] = useState(false);
  const anchorTime = useRef<number | undefined>(undefined);
  const request = useRef<AbortController | null>(null);
  const latest = useRef(p);
  latest.current = p;
  const selection = useRef(cursor);
  selection.current = cursor;
  const frame = view.frame;
  const current = view.page ?? (p.bars.length ? p.bars : loaded);
  const bars = useMemo(
    () => history.filter((b) => b.start < current[0]?.start).concat(current),
    [history, current],
  );
  const index = cursor ? bars.findIndex((b) => b.start === cursor.bar.start) : bars.length - 1;
  const row = bars[index] ?? bars.at(-1);
  const stale = !!cursor && (!row || index < 0 || signature(row) !== signature(cursor.bar));
  const valid = useMemo(() => validBars(bars), [bars]);
  const tick = p.tick ?? "";
  const digits =
    +tick > 0
      ? decimalPlaces(tick)
      : Math.min(
          10,
          Math.max(
            2,
            ...p.levels.map((l) => decimalPlaces(String(l.price))),
            ...bars.slice(-100).flatMap((b) => fields.map(([key]) => decimalPlaces(b[key]))),
          ),
        );
  const value = cursor && row ? (mode ? row[mode] : String(cursor.price)) : "";
  const price = tickPrice(value, tick);
  const available = useChartFrames(
    p.entry && p.online ? p.source?.composite_id : undefined,
    p.frame,
  );
  const stopBar = frame === p.entry?.stopFrame ? p.entry?.stopBar : undefined;
  const rootField = p.side === "buy" ? "low" : "high";
  const rootPrice = Number(stopBar?.[rootField]);
  const rootMatches =
    !!stopBar &&
    rootPrice > 0 &&
    bars.some(
      (b) =>
        b.start === stopBar.start &&
        b.end === stopBar.end &&
        !b.session_conflict &&
        +b[rootField] === rootPrice,
    );
  const levels = p.levels
    .filter((l) => Number.isFinite(l.price) && l.price > 0)
    .map((l) =>
      p.entry && l.color === "down"
        ? {
            ...l,
            at: rootMatches ? stopBar?.start : undefined,
            markerPrice: rootMatches ? rootPrice : undefined,
          }
        : p.entry?.atr && l.color === "accent" && p.entry.reference && frame === p.entry.ruleFrame
          ? { ...l, at: p.entry.reference - 1 }
          : l,
    );
  const busy = !!waiting;
  const canView = !!(p.online && active && p.source && p.bars.length && !failed);
  const [refreshFailed, setRefreshFailed] = useState(false);
  const [retryTail, bumpTail] = useState(0);
  const lastRetry = useRef(0);
  const sourceId = p.source?.composite_id,
    revision = p.source?.revision_id,
    calendar = p.source?.calendar;
  useEffect(() => {
    setRefreshFailed(false);
    if (
      !view.page ||
      view.historical ||
      !canView ||
      busy ||
      retryView ||
      !sourceId ||
      !revision ||
      !calendar ||
      frame === p.frame
    )
      return;
    const page = view.page;
    const source = { composite_id: sourceId, revision_id: revision, calendar, timeframe: frame };
    let timer: number;
    const abort = new AbortController();
    const stop = () => {
      abort.abort();
      clearTimeout(timer);
    };
    const hide = () => {
      if (document.hidden) stop();
    };
    async function update() {
      if (abort.signal.aborted || document.hidden || !navigator.onLine) return;
      try {
        const now = Date.now();
        const tail = await readBars(source, now, abort.signal, 8);
        if (abort.signal.aborted) return;
        const rows =
          refreshEntryWindow(page, tail) ??
          refreshEntryWindow(page, await readBars(source, now, abort.signal));
        if (abort.signal.aborted) return;
        if (!rows) throw Error("No matching chart window");
        setRefreshFailed(false);
        if (rows !== page) {
          setView((old) => (old.page === page ? { ...old, page: rows } : old));
          return;
        }
      } catch {
        if (abort.signal.aborted) return;
        setRefreshFailed(true);
      }
      timer = window.setTimeout(update, 60000);
    }
    const last = page.at(-1)!;
    // Check early at calendar boundaries (short months and NY clock changes).
    // The composite response alone decides whether a candle has actually closed.
    const span = frame === "MN" ? 28 * 1440 : intervals[frame];
    const lead = ["D1", "W1", "MN"].includes(frame) ? 60 : 0;
    const delay = last.end + (span - lead) * 60000 - Date.now() + 3000;
    const retry = lastRetry.current !== retryTail;
    lastRetry.current = retryTail;
    // Monthly spans can exceed the maximum browser timer. Wake locally only
    // until the estimated boundary, without polling the network in between.
    const due = Date.now() + (retry ? 0 : delay <= 0 ? 60000 : delay);
    function schedule() {
      const left = due - Date.now();
      timer = left > 86400000
        ? window.setTimeout(schedule, 86400000)
        : window.setTimeout(update, Math.max(0, left));
    }
    schedule();
    document.addEventListener("visibilitychange", hide);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", hide);
    };
  }, [
    view.page,
    view.historical,
    frame,
    p.frame,
    canView,
    busy,
    retryView,
    sourceId,
    revision,
    calendar,
    retryTail,
  ]);
  // Foreign windows never outlive their originating session on resume.
  useEffect(() => {
    if (p.entry && (!p.online || !p.bars.length || !active)) {
      setView((old) => (old.page ? { frame: p.frame, sequence: old.sequence + 1 } : old));
      setHistory([]);
      setCursor(undefined);
      setRetry(undefined);
      setMode(undefined);
      anchorTime.current = undefined;
    }
  }, [p.entry !== undefined, p.online, p.bars.length > 0, active, p.frame]);
  useEffect(() => {
    function abort() {
      request.current?.abort();
      request.current = null;
      setWaiting("");
      applied.current = false;
    }
    function hide() {
      if (document.hidden) {
        abort();
        if (p.entry) {
          select();
          setRetry(undefined);
        }
      }
    }
    document.addEventListener("visibilitychange", hide);
    return () => {
      document.removeEventListener("visibilitychange", hide);
      abort();
    };
  }, [p.online, active, p.context, p.bars.length > 0]);

  async function change(frame: string, target?: Focus) {
    const spec = p.entry;
    if (!canView || !spec || !p.source || document.hidden || applied.current) return;
    if (frame !== p.frame && available.frames && !available.frames.includes(frame)) {
      warning("当前行情源暂不支持该周期");
      return;
    }
    request.current?.abort();
    controller.current?.abort();
    controller.current = null;
    setRetry(undefined);
    warning("");
    setWaiting("");
    status("idle");
    if (!target && frame === view.frame && !retryView) return;
    const stop = target === "stop" ? spec.stopBar : undefined;
    if (target === "stop" && !stop?.start) {
      warning("等待止损参考柱");
      return;
    }
    const when =
      target === "entry"
        ? spec.reference
          ? spec.reference - 1
          : undefined
        : target === "latest"
          ? undefined
          : (stop?.start ??
            anchorTime.current ??
            cursor?.bar.start ??
            controls.current?.center?.());
    const abort = new AbortController();
    request.current = abort;
    setWaiting("正在读取 " + frame);
    try {
      const source = { ...p.source, timeframe: frame };
      let page = frame === p.frame ? p.bars : await readBars(source, Date.now(), abort.signal);
      if (abort.signal.aborted) return;
      const historical = when != null && (!page.length || when < page[0].start);
      if (historical && when != null) {
        const before = Math.min(Date.now(), when + 22 * intervals[frame] * 60000);
        page = await readBars(source, before, abort.signal);
        // Sparse sessions can have no subsequent 22 bars. Read up to the target close, never bridge a gap.
        if (!abort.signal.aborted && !page.length && stop?.end && stop.end < before)
          page = await readBars(source, stop.end, abort.signal);
      }
      if (abort.signal.aborted) return;
      if (
        stop?.start &&
        stop.end &&
        stop.open &&
        stop.close &&
        stop.high &&
        stop.low &&
        page.length &&
        stop.start >= page.at(-1)!.end
      ) {
        const { start, end, open, close, high, low } = stop;
        page = [
          ...page,
          { start, end, open, close, high, low, time_closed: false, source_confirmed: false },
        ];
      }
      if (!page.length || !validBars(page)) throw Error("Invalid chart window");
      const match = when == null ? undefined : page.find((b) => b.start <= when && when < b.end);
      const nearest =
        when == null
          ? undefined
          : (match ??
            page.reduce((prev, b) =>
              Math.abs(b.start - when) < Math.abs(prev.start - when) ? b : prev,
            ));
      const field = p.side === "buy" ? "low" : "high";
      const exact =
        stop &&
        match &&
        !match.session_conflict &&
        match.start === stop.start &&
        match.end === stop.end &&
        +match[field] === Number(stop[field]);
      const follow = !target && cursor && match;
      setMode(exact ? field : undefined);
      if (exact && match) setCursor({ bar: match, price: Number(match[field]) });
      else if (follow && cursor) setCursor({ bar: follow, price: +price || cursor.price });
      else setCursor(undefined);
      anchorTime.current = target ? undefined : when;
      if (stop && !exact) warning("止损参考柱与当前行情不一致");
      else if (when != null && !match) warning("该时段没有对应 K 线，请重新选取");
      setHistory([]);
      setHidden("");
      setManual(false);
      setView({
        frame,
        page: page === p.bars ? undefined : page,
        sequence: view.sequence + 1,
        focus: nearest?.start,
        historical,
      });
    } catch {
      if (!abort.signal.aborted) setRetry({ frame, target });
    } finally {
      if (request.current === abort) setWaiting("");
    }
  }
  const writable =
    p.online &&
    p.bars.length > 0 &&
    valid &&
    active &&
    !failed &&
    !!p.apply &&
    !!p.actions?.length &&
    +tick > 0;
  useEffect(() => {
    if (stale) {
      setCursor(undefined);
      warning("所选行情已更新，请重新选取");
    }
  }, [stale]);
  useEffect(() => {
    const abort = () => {
      controller.current?.abort();
      controller.current = null;
    };
    const visibility = () => {
      if (document.hidden) {
        abort();
        status((s) => (s === "loading" ? "idle" : s));
      }
    };
    document.addEventListener("visibilitychange", visibility);
    if (active && p.online) status((s) => (s === "loading" ? "idle" : s));
    return () => {
      document.removeEventListener("visibilitychange", visibility);
      abort();
    };
  }, [active, p.online]);
  async function older(retry = false) {
    if (
      document.hidden ||
      !active ||
      busy ||
      !p.source ||
      !p.online ||
      !bars.length ||
      controller.current ||
      (!retry && olderState !== "idle")
    )
      return;
    const abort = (controller.current = new AbortController());
    status("loading");
    try {
      const page = await readBars({ ...p.source, timeframe: frame }, bars[0].start, abort.signal);
      if (abort.signal.aborted) return;
      const older = page.filter((b) => b.start < bars[0].start);
      if (!validBars(older)) throw Error("Invalid history");
      const overlap = page.filter((b) => b.start >= bars[0].start);
      if (
        overlap.some((b) => {
          const match = bars.find((r) => r.start === b.start);
          return match && signature(match) !== signature(b);
        })
      ) {
        select();
        warning("历史行情已修订，请返回重新查看");
        status("end");
        setFailed(true);
        return;
      }
      if (older.length) setHistory((prev) => older.concat(prev));
      status(older.length ? "idle" : "end");
    } catch {
      if (!abort.signal.aborted) status("error");
    } finally {
      if (controller.current === abort) controller.current = null;
    }
  }
  function select(c?: Cursor) {
    anchorTime.current = undefined;
    setMode(undefined);
    setCursor(c);
    warning("");
  }
  function move(i: number) {
    anchorTime.current = undefined;
    const bar = bars[i];
    if (bar) {
      setCursor({ bar, price: mode ? +bar[mode] : (cursor?.price ?? +bar.close) });
      warning("");
    }
  }
  async function apply(a: PriceAction) {
    if (busy || retryView) return;
    if (
      !navigator.onLine ||
      applied.current ||
      !writable ||
      !cursor ||
      !price ||
      stale ||
      !selectableBar(row) ||
      document.hidden
    )
      return;
    const entry = p.referencePrice;
    if (entry && a.field !== "target") {
      const higher = (p.side === "buy") === (a.field === "tp");
      if (higher ? +price <= entry : +price >= entry) {
        warning(a.label + "需" + (higher ? "高于" : "低于") + "参考入场价");
        return;
      }
    }
    applied.current = true;
    const pick: Parameters<ApplyPick>[0] = {
      context: p.context,
      field: a.field,
      price,
      bar: row,
      mode: mode ?? "cursor",
      viewFrame: frame,
    };
    if (p.entry && p.source && (frame !== p.frame || row.start < p.bars[0].start)) {
      const abort = new AbortController();
      request.current = abort;
      setWaiting("核对选中价格…");
      try {
        const page = await readBars({ ...p.source, timeframe: frame }, row.end, abort.signal);
        if (abort.signal.aborted) return;
        const checked = page.find((b) => b.start === row.start);
        if (checked && validBars(page))
          pick.verified = { frame, revision: p.source.revision_id, bar: checked };
      } catch {
        if (abort.signal.aborted) return;
        applied.current = false;
        warning("未能核对行情，请重试");
        return;
      } finally {
        if (!abort.signal.aborted) setWaiting("");
      }
    }
    if (
      selection.current !== cursor ||
      !Object.is(latest.current.referencePrice, entry) ||
      !navigator.onLine ||
      document.hidden ||
      !latest.current.online ||
      !latest.current.bars.length ||
      !latest.current.actions?.some((item) => item.field === a.field) ||
      !latest.current.apply?.(pick)
    ) {
      applied.current = false;
      select();
      warning("表单或行情已变化，请重新选取");
      return;
    }
    p.close();
  }
  const fallback = (
    <div className="trade-fallback">
      {(frame === p.frame ? p.fallback : undefined) ?? (
        <PlanCandleChart
          full={false}
          fallback={() => {}}
          bars={bars}
          symbol={p.symbol}
          timeframe={frame}
          selected={index < 0 ? bars.length - 1 : index}
          points={[]}
        />
      )}
      <p>交互图暂不可用，可返回继续查看</p>
      <button type="button" onClick={() => setFailed(false)}>
        重试
      </button>
    </div>
  );
  if (!row || !valid) return <div className="trade-view">暂无可核对的 K 线，请返回重试</div>;
  const selected = !!cursor && !stale;
  const raw = mode && price && +value !== +price ? displayDecimal(value, digits) + " → " : "";
  const error =
    waiting ||
    warn ||
    (!p.online || !p.bars.length
      ? "上次行情 · 仅供查看"
      : !selectableBar(row)
        ? row.time_closed === false
          ? "参考柱 · 仅供查看"
          : "该柱时段冲突，无法取价"
        : !p.side && p.actions?.length
          ? "请先选择方向"
          : "");
  return (
    <div
      className={p.entry ? "trade-view entry-view" : "trade-view"}
      data-locked={selected}
      data-readonly={(p.entry && (!p.online || !p.bars.length)) || undefined}
      data-bar-count={bars.length}
    >
      {p.entry ? (
        <>
          <FrameBar
            available={available}
            enabled={canView && !applied.current}
            frame={frame}
            change={change}
          />
          <div className="trade-meta">
            <span>
              {displayLocalTime(row.start)} {displayOffset(row.start)}
            </span>
            <span>振幅 {distance(p.symbol, +row.high - +row.low, digits)}</span>
          </div>
        </>
      ) : (
        <div className="trade-meta">
          <span>自建 · {p.caption || "已收盘"}</span>
          <span>
            {displayLocalTime(row.start)} {displayOffset(row.start)}
          </span>
        </div>
      )}
      <div className="trade-ohlc">
        {fields.map(([key, label]) => (
          <button
            type="button"
            key={key}
            aria-pressed={selected && mode === key}
            onClick={() => {
              anchorTime.current = undefined;
              setMode(key);
              setCursor({ bar: row, price: +row[key] });
              warning("");
            }}
          >
            <span>{label}</span>
            <b>{displayDecimal(row[key], digits)}</b>
          </button>
        ))}
      </div>
      <div className="trade-plot">
        {failed
          ? fallback
          : active && (
              <ChartBoundary onFailure={() => setFailed(true)} fallback={fallback}>
                <CandleSurface
                  controls={controls}
                  bars={bars}
                  levels={levels}
                  digits={digits}
                  entry={
                    p.entry
                      ? {
                          frame,
                          focus: view.focus,
                          sequence: view.sequence,
                          manual: setManual,
                          navigated: () => {
                            anchorTime.current = undefined;
                          },
                        }
                      : undefined
                  }
                  points={frame === p.entry?.ruleFrame || !p.entry ? p.points : undefined}
                  cursor={
                    stale || !cursor ? undefined : price ? { ...cursor, price: +price } : cursor
                  }
                  select={select}
                  fail={() => setFailed(true)}
                  clipped={setHidden}
                  older={() => void older()}
                />
              </ChartBoundary>
            )}
        {p.entry && manual && (
          <button
            type="button"
            className="entry-auto"
            aria-label="恢复纵轴自动适配"
            onClick={() => controls.current?.auto?.()}
          >
            自动
          </button>
        )}
        {refreshFailed && !retryView && (
          <button type="button" className="trade-hidden" onClick={() => bumpTail((n) => n + 1)}>
            刷新 {frame}
          </button>
        )}
        {retryView && (
          <button
            type="button"
            className="trade-hidden"
            onClick={() => change(retryView.frame, retryView.target)}
          >
            重试 {retryView.frame}
          </button>
        )}
        {hidden && !refreshFailed && !retryView && olderState !== "error" && (
          <button
            type="button"
            className="trade-hidden"
            data-bottom={(p.entry && hidden.startsWith("↓")) || undefined}
            onClick={() => {
              if (p.entry) controls.current?.fit?.();
              else {
                select();
                controls.current?.reset(true);
              }
            }}
          >
            {hidden}
            {!p.entry && " · 显示全部价位"}
          </button>
        )}
        {olderState === "error" && (
          <button type="button" className="trade-hidden" onClick={() => void older(true)}>
            重试更早行情
          </button>
        )}
      </div>
      {!p.entry && (
        <div className="trade-meta">
          <span>收盘 {displayLocalTime(row.end)}</span>
          <span>
            {olderState === "loading"
              ? "加载更早行情…"
              : selected
                ? "已锁定 · 轻点取消"
                : olderState === "end"
                  ? "已到最早"
                  : "长按查看价格"}
          </span>
        </div>
      )}
      <div className="trade-tools">
        {(!p.entry || selected) && (
          <>
            <button
              type="button"
              aria-label="上一根"
              disabled={index <= 0}
              onClick={() => move(index - 1)}
            >
              <ChevronLeft />
            </button>
            <button
              type="button"
              aria-label="下一根"
              disabled={index === bars.length - 1}
              onClick={() => move(index + 1)}
            >
              <ChevronRight />
            </button>
          </>
        )}
        <button
          type="button"
          aria-label="十字线"
          aria-pressed={selected}
          onClick={() => (selected ? select() : controls.current?.inspect())}
        >
          <Crosshair />
        </button>
        {(!p.entry || !selected) && (
          <>
            <button
              type="button"
              aria-label="缩小 K 线"
              onClick={() => controls.current?.zoom(1.45)}
            >
              <Minus />
            </button>
            <button
              type="button"
              aria-label="放大 K 线"
              onClick={() => controls.current?.zoom(0.7)}
            >
              <Plus />
            </button>
          </>
        )}
        {p.entry && (
          <button type="button" aria-label="显示全部价位" onClick={() => controls.current?.fit?.()}>
            <Maximize />
          </button>
        )}
        <button
          type="button"
          aria-label="定位最新"
          onClick={() => {
            select();
            if (view.page) void change(frame, "latest");
            else controls.current?.reset(false);
          }}
        >
          <LocateFixed />
        </button>
      </div>
      <section className="trade-bottom">
        {selected && (writable || p.entry) ? (
          <>
            <div className="trade-price">
              {[-1, 1].map((d) => (
                <button
                  type="button"
                  key={d}
                  disabled={!tickPrice(value, tick, d)}
                  aria-label={d < 0 ? "降低一个最小价位" : "提高一个最小价位"}
                  onClick={() => select({ bar: row, price: +tickPrice(value, tick, d) })}
                >
                  {d < 0 ? <Minus /> : <Plus />}
                </button>
              ))}
              <output>
                {mode ? { open: "开盘", high: "最高", low: "最低", close: "收盘" }[mode] : "光标"} ·{" "}
                {raw}
                {price || displayDecimal(value, digits)}
                {p.entry && (
                  <small>
                    {levels
                      .filter((l) => l.color === "accent" || l.color === "down")
                      .map(
                        (l) =>
                          (l.markerPrice && row.start === l.at && mode === rootField
                            ? "止损偏移"
                            : "距" + l.label) +
                          " " +
                          distance(p.symbol, l.price - Number(price || value), digits),
                      )
                      .join(" · ")}
                  </small>
                )}
              </output>
            </div>
            {writable ? (
              <div className="trade-actions">
                {p.entry?.stopFrame && (
                  <button type="button" disabled className="entry-auto-stop">
                    K 线止损
                  </button>
                )}
                {p.actions?.map((a) => (
                  <button
                    key={a.field}
                    data-field={a.field}
                    type="button"
                    disabled={busy || !!retryView || !price || !selectableBar(row) || !p.side}
                    onClick={() => apply(a)}
                  >
                    <span>设为{a.label}</span>
                    {!p.entry && <small>{a.value || "未设置"}</small>}
                  </button>
                ))}
              </div>
            ) : (
              <div className="trade-info">仅供查看</div>
            )}
          </>
        ) : p.entry ? (
          <EntryLevels
            spec={p.entry}
            levels={levels}
            frame={frame}
            change={change}
            digits={digits}
            trend={!!p.points}
          />
        ) : (
          <>
            <div className="trade-levels">
              {levels.map((l) => (
                <div key={l.label}>
                  <span>{l.label}</span>
                  <strong style={{ color: "var(--" + l.color + ")" }}>
                    {l.price.toFixed(digits)}
                  </strong>
                </div>
              ))}
            </div>
            <div className="trade-info">{p.info}</div>
          </>
        )}
        {error && <small role="status">{error}</small>}
      </section>
      {p.entry && p.retry && !p.bars.length && p.online && (
        <button type="button" onClick={p.retry}>
          重试行情
        </button>
      )}
      {!p.entry && <ChartCredit />}
    </div>
  );
}
