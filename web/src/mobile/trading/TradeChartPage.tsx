import { Component, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, Crosshair, LocateFixed, Minus, Plus, Waypoints } from "lucide-react";
import { MobileFullPage, useOverlayActive } from "../WatchOverlays";
import { displayLocalTime, displayOffset } from "../displayTime";
import type { CaptureSource, ExitLinePoint } from "./trading";
import PlanCandleChart, { type PlanBar } from "./PlanCandleChart";
import { readBars } from "./planBars";
import { displayDecimal } from "./format";
import { decimalPlaces } from "./directOpenSizing";
import {
  selectableBar,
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

type Props = {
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
      title={p.symbol + " · " + p.frame + (p.side === "buy" ? "  多" : p.side === "sell" ? "  空" : "")}
      open={open}
      close={() => setOpen(false)}
      onClosed={() => {
        p.close();
        if (valid && handoff.current) p.editLine?.();
      }}
      headerActions={
        valid && p.editLine ? (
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
        ) : undefined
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
  const current = p.bars.length ? p.bars : loaded;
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
  const levels = p.levels.filter((l) => Number.isFinite(l.price) && l.price > 0);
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
      const page = await readBars({ ...p.source, timeframe: p.frame }, bars[0].start, abort.signal);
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
    setMode(undefined);
    setCursor(c);
    warning("");
  }
  function move(i: number) {
    const bar = bars[i];
    if (bar) {
      setCursor({ bar, price: mode ? +bar[mode] : (cursor?.price ?? +bar.close) });
      warning("");
    }
  }
  function apply(a: PriceAction) {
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
    if (!p.apply?.({ context: p.context, field: a.field, price, bar: row, mode: mode ?? "cursor" })) {
      applied.current = false;
      select();
      warning("表单或行情已变化，请重新选取");
      return;
    }
    p.close();
  }
  const fallback = (
    <div className="trade-fallback">
      {p.fallback ?? (
        <PlanCandleChart
          full={false}
          fallback={() => {}}
          bars={bars}
          symbol={p.symbol}
          timeframe={p.frame}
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
    warn ||
    (!p.online || !p.bars.length
      ? "上次行情 · 仅供查看"
      : !selectableBar(row)
        ? "该柱时段冲突，无法取价"
        : !p.side && p.actions?.length
          ? "请先选择方向"
          : "");
  return (
    <div className="trade-view" data-locked={selected} data-bar-count={bars.length}>
      <div className="trade-meta">
        <span>自建 · {p.caption || "已收盘"}</span>
        <span>
          {displayLocalTime(row.start)} {displayOffset(row.start)}
        </span>
      </div>
      <div className="trade-ohlc">
        {fields.map(([key, label]) => (
          <button
            type="button"
            key={key}
            aria-pressed={selected && mode === key}
            onClick={() => {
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
                  points={p.points}
                  cursor={stale || !cursor ? undefined : price ? { ...cursor, price: +price } : cursor}
                  select={select}
                  fail={() => setFailed(true)}
                  clipped={setHidden}
                  older={() => void older()}
                />
              </ChartBoundary>
            )}
        {hidden && olderState !== "error" && (
          <button
            type="button"
            className="trade-hidden"
            onClick={() => {
              select();
              controls.current?.reset(true);
            }}
          >
            {hidden} · 显示全部价位
          </button>
        )}
        {olderState === "error" && (
          <button type="button" className="trade-hidden" onClick={() => void older(true)}>
            重试更早行情
          </button>
        )}
      </div>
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
      <div className="trade-tools">
        <button type="button" aria-label="上一根" disabled={index <= 0} onClick={() => move(index - 1)}>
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
        <button
          type="button"
          aria-label="十字线"
          aria-pressed={selected}
          onClick={() => (selected ? select() : controls.current?.inspect())}
        >
          <Crosshair />
        </button>
        <button type="button" aria-label="缩小 K 线" onClick={() => controls.current?.zoom(1.45)}>
          <Minus />
        </button>
        <button type="button" aria-label="放大 K 线" onClick={() => controls.current?.zoom(0.7)}>
          <Plus />
        </button>
        <button
          type="button"
          aria-label="定位最新"
          onClick={() => {
            select();
            controls.current?.reset(false);
          }}
        >
          <LocateFixed />
        </button>
      </div>
      <section className="trade-bottom">
        {selected && writable ? (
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
                {mode ? { open: "开盘", high: "最高", low: "最低", close: "收盘" }[mode] : "光标"} · {raw}
                {price || "—"}
              </output>
            </div>
            <div className="trade-actions">
              {p.actions?.map((a) => (
                <button
                  key={a.field}
                  type="button"
                  disabled={!price || !selectableBar(row) || !p.side}
                  onClick={() => apply(a)}
                >
                  <span>设为{a.label}</span>
                  <small>{a.value || "未设置"}</small>
                </button>
              ))}
            </div>
          </>
        ) : (
          <>
            <div className="trade-levels">
              {levels.map((l) => (
                <div key={l.label}>
                  <span>{l.label}</span>
                  <strong style={{ color: "var(--" + l.color + ")" }}>{l.price.toFixed(digits)}</strong>
                </div>
              ))}
            </div>
            <div className="trade-info">{p.info}</div>
          </>
        )}
        {error && <small role="status">{error}</small>}
      </section>
      <ChartCredit />
    </div>
  );
}
