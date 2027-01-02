import {useTradingEnvironment} from "./environment";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowRight,
  Check,
  ChevronLeft,
  ChevronRight,
  Crosshair,
  Hand,
  Maximize,
  PenLine,
  RotateCcw,
} from "lucide-react";
import { errorMessage } from "../../api";
import { MobileFullPage, MobileConfirm } from "../WatchOverlays";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { displayLocalTime, displayOffset } from "../displayTime";
import { decimalPlaces } from "./directOpenSizing";
import { anchorPrice, lineProblem, selectableTrendBar, signature } from "./chartData";
import CandleSurface, { type Commands, type PlotView } from "./CandleSurface";
import { ChartBoundary } from "./TradeChartPage";
import { trendAt, type PlanBar } from "./PlanCandleChart";
import type { CaptureSource, ExitLinePoint as Point } from "./trading";
import { useTrendBars } from "./useTrendBars";
import "./trend-line.css";

export type TrendProps = {
  accountId: string;
  symbol: string;
  side: string;
  module: "entry" | "protection" | "exit" | "add";
  identity: string;
  tick?: string;
  candle: CaptureSource & { timeframe: string };
  direction: "above" | "below";
  summary: string;
  value: Point[];
  frames?: string[];
  snapshot?: PlanBar[];
  online?: boolean;
  apply(points: Point[], frame: string): void;
};
type Draft = {
  points: Point[];
  evidence: (string | undefined)[];
  start?: number;
  field: Point["field"];
  price: string;
  editing: 0 | 1 | 2;
  pan?: boolean;
  view?: PlotView;
};
const labels = { entry: "入场", protection: "保护", add: "加仓", exit: "平仓" };
const fields = [
  ["open", "开"],
  ["high", "高"],
  ["low", "低"],
  ["close", "收"],
] as const;
const noop = () => {};
const local = (stamp: number) => displayLocalTime(stamp).replaceAll("-", "/");

function initial(points: Point[], above: boolean, bars?: PlanBar[]): Draft {
  const last = points.at(-1);
  const editing = points.length === 2 ? 2 : points.length === 1 ? 1 : 0;
  return {
    points,
    editing,
    price: last?.price ?? "",
    field: last?.field ?? (above ? "high" : "low"),
    start: editing === 2 ? last?.start : undefined,
    evidence: points.map((p) => {
      const bar = bars?.find((b) => b.start === p.start);
      return bar && signature(bar);
    }),
  };
}

function Step({ delta, move, disabled }: { delta: -1 | 1; move(n: number): void; disabled: boolean }) {
  const timer = useRef<number>(undefined);
  const repeated = useRef(false);
  const latest = useRef(move);
  latest.current = move;
  const stop = useCallback(() => {
    window.clearTimeout(timer.current);
    timer.current = undefined;
  }, []);
  useEffect(() => {
    const halted = () => {
      repeated.current = true;
      stop();
    };
    if (disabled) stop();
    document.addEventListener("visibilitychange", halted);
    window.addEventListener("blur", halted);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", halted);
      window.removeEventListener("blur", halted);
    };
  }, [disabled, stop]);
  return (
    <Button
      type="button"
      variant="plain"
      disabled={disabled}
      aria-label={delta < 0 ? "上一根" : "下一根"}
      onPointerDown={(e) => {
        if (e.button !== 0) return;
        stop();
        repeated.current = false;
        e.currentTarget.setPointerCapture(e.pointerId);
        const advance = () => {
          if (document.hidden) return;
          repeated.current = true;
          latest.current(delta);
          timer.current = window.setTimeout(advance, 125);
        };
        timer.current = window.setTimeout(advance, 365);
      }}
      onPointerCancel={stop}
      onPointerUp={stop}
      onLostPointerCapture={stop}
      onClick={(e) => {
        if (!e.detail || !repeated.current) move(delta);
      }}
    >
      {delta < 0 ? <ChevronLeft /> : <ChevronRight />}
    </Button>
  );
}

type Verification = { value: string; latest: number; count: number; revision_id: string; timeframe: string };
async function verify(
  planAction:import("./trading").PlanAction,
  p: TrendProps,
  frame: string,
  points: Point[],
  rows: PlanBar[],
  line: number,
  signal: AbortSignal,
) {
  const count = rows.length - rows.findIndex((b) => b.start === points[0].start),
    latest = rows.at(-1)!.start;
  const ohlc = points.map((point) => {
    const b = rows.find((row) => row.start === point.start)!;
    return fields.map(([key]) => String(b[key]));
  });
  const { composite_id, revision_id, calendar } = p.candle;
  const result = await planAction<Verification>(
    "trend",
    {
      account_id: p.accountId,
      symbol: p.symbol,
      module: p.module,
      composite_id,
      revision_id,
      calendar,
      timeframe: frame,
      points,
      tick: p.tick,
      count,
      latest,
      ohlc,
    },
    signal,
  );
  if (
    result.revision_id !== revision_id ||
    result.timeframe !== frame ||
    result.latest !== latest ||
    result.count !== count ||
    !(+result.value > 0) ||
    Math.abs(+result.value - line) > Number(p.tick) * 0.0001
  )
    throw new Error("线值或行情已变化，请重新核对");
}

export default function TrendLineEditor(props: TrendProps & { close(): void }) {
  const {planAction}=useTradingEnvironment().trading;
  const { accountId, identity, symbol, side, candle, frames = ["H4", "D1"], tick = "", snapshot } = props;
  const key = JSON.stringify([
    accountId,
    identity,
    symbol,
    side,
    props.module,
    props.direction,
    props.value,
    candle.composite_id,
    candle.revision_id,
    candle.calendar,
    candle.timeframe,
    frames,
    tick,
  ]);
  const bound = useRef(key);
  const changed = bound.current !== key;
  const [open, setOpen] = useState(true);
  const [dirty, setDirty] = useState(false);
  const [reset, setReset] = useState(false);
  const [failure, setFailure] = useState(false);
  const [retryChart, setRetryChart] = useState(0);
  const [chartReady, setChartReady] = useState(false);
  const [online, setOnline] = useState(navigator.onLine && !document.hidden);
  const controls = useRef<Commands>(undefined);
  const request = useRef<AbortController>(undefined);
  const [submitting, setSubmitting] = useState(false);
  const [problem, setProblem] = useState("");
  const [validated, setValidated] = useState(false);
  const [manual, setManual] = useState(false);
  const above = props.direction === "above";
  const [drafts, setDrafts] = useState<Record<string, Draft>>(() => ({
    [candle.timeframe]: initial(props.value, above, snapshot),
  }));
  const [session, setSession] = useState<{ frame: string; first?: number; sequence: number }>({
    frame: candle.timeframe,
    first: props.value[0]?.start,
    sequence: 0,
  });
  const { frame, first, sequence } = session;
  const draft = drafts[frame];
  const { points, field, editing, pan } = draft;
  const done = editing === 2;
  const title = editing === 0 ? "起点 A" : "终点 B";
  const allowed = online && props.online !== false && !changed && open;
  const data = useTrendBars(candle, frame, first, snapshot, allowed);
  const { rows, ready } = data;
  const stable = data.loadedFrame === frame;
  const live = ready && !failure && chartReady && !submitting && allowed;
  const digits = decimalPlaces(tick);
  const fmt = (n: number) => (n > 0 && Number.isFinite(n) ? n.toFixed(digits) : "—");
  const currentIndex =
    draft.start != null
      ? rows.findIndex((b) => b.start === draft.start)
      : Math.max(0, rows.length - 1 - (editing === 0 ? 27 : 10));
  const bar = stable ? rows[currentIndex] : undefined;
  const last = rows.length - 1;
  const value = field === "price" ? draft.price : bar ? String(bar[field]) : "";
  const price = anchorPrice(value, tick);
  const point = bar && price ? { start: bar.start, price, field } : undefined;
  const preview = points.slice();
  if (!done && point) preview[editing] = point;
  const evidence = draft.evidence.slice();
  if (!done && bar) evidence[editing] = signature(bar);
  const invalid =
    !tick || !accountId
      ? "等待合约精度或账户信息"
      : !frames.includes(frame)
        ? "该周期未开放"
        : !done && (!bar || !selectableTrendBar(bar))
          ? "请选择已收盘、来源已确认且无冲突的 K 线"
          : !done && !price
            ? "请输入大于零的价格，最小变动 " + Number(tick)
            : editing === 0 && bar && (currentIndex === last || bar.start >= (points[1]?.start ?? Infinity))
              ? "起点 A 须早于终点 B"
              : editing === 1 && bar && (!points[0] || bar.start <= points[0].start)
                ? "终点 B 须晚于起点 A"
                : "";
  const span = stable && preview.length === 2 ? lineProblem(rows, preview, tick, evidence) : "";
  const line = !span && stable && preview.length === 2 ? trendAt(rows, preview, last) : undefined;
  const localError =
    invalid || span || (preview.length === 2 && !(Number(line) > 0) ? "线值须大于零，请调整锚点" : "");
  const readyToCheck = live && done && !localError && !data.paging && !data.problem;
  const checkKey = JSON.stringify([frame, points, key]);
  const abort = () => {
    request.current?.abort();
    request.current = undefined;
  };
  useEffect(() => {
    function resume() {
      abort();
      setSubmitting(false);
      setValidated(false);
      setOnline(navigator.onLine && !document.hidden);
    }
    window.addEventListener("online", resume);
    window.addEventListener("offline", resume);
    document.addEventListener("visibilitychange", resume);
    return () => {
      abort();
      window.removeEventListener("online", resume);
      window.removeEventListener("offline", resume);
      document.removeEventListener("visibilitychange", resume);
    };
  }, []);
  useEffect(() => {
    if (!ready || !stable || !rows.length) return;
    // Record the candidate's UTC identity before a new tail or older page arrives.
    setDrafts((old) => {
      const d = old[frame];
      if (d.start != null && d.evidence.every(Boolean)) return old;
      return {
        ...old,
        [frame]: {
          ...d,
          start: d.start ?? bar?.start,
          evidence: d.points.map((p, i) => {
            const b = rows.find((r) => r.start === p.start);
            return d.evidence[i] ?? (b && signature(b));
          }),
        },
      };
    });
  }, [frame, ready, rows, stable]);
  // Validate against the actual account and trading calendar before offering
  // Apply. An apply recheck also covers time spent reviewing a completed pair.
  const current = useRef({ rows, key, allowed, ready });
  current.current = { rows, key, allowed, ready };
  async function validate(apply: boolean) {
    if (!readyToCheck || line == null || document.hidden || !navigator.onLine) return;
    abort();
    const controller = new AbortController();
    request.current = controller;
    if (apply) setSubmitting(true);
    setProblem("");
    try {
      await verify(planAction,props, frame, points, rows, line, controller.signal);
      const latest = current.current;
      if (
        controller.signal.aborted ||
        latest.rows !== rows ||
        latest.key !== key ||
        !latest.allowed ||
        !latest.ready ||
        document.hidden ||
        !navigator.onLine
      )
        return;
      if (apply) {
        setOpen(false);
        props.apply(points, frame);
      } else setValidated(true);
    } catch (error) {
      if (!controller.signal.aborted) {
        setValidated(false);
        setProblem(errorMessage(error));
      }
    } finally {
      if (request.current === controller) {
        request.current = undefined;
        setSubmitting(false);
      }
    }
  }
  const preflight =
    ready && done && !localError && !data.paging && !data.problem && chartReady && !failure && allowed;
  useEffect(() => {
    setValidated(false);
    setProblem("");
    if (preflight) void validate(false);
    return () => {
      abort();
      setSubmitting(false);
    };
  }, [preflight, rows, checkKey]);
  function patch(change: Partial<Draft>, edited = true) {
    if (edited) setDirty(true);
    setDrafts((old) => ({ ...old, [frame]: { ...old[frame], ...change } }));
  }
  function switchFrame(next: string) {
    if (frame === next || submitting || !allowed) return;
    abort();
    setDirty(true);
    setValidated(false);
    const view = stable ? controls.current?.snapshot?.() : draft.view;
    const other = drafts[next] ?? initial([], above);
    setDrafts({ ...drafts, [frame]: { ...draft, view }, [next]: other });
    const starts = [other.points[0]?.start, other.start, other.view?.stamp].filter(
      (t): t is number => t != null,
    );
    setSession({ frame: next, sequence: sequence + 1, first: starts.length ? Math.min(...starts) : undefined });
  }
  function select(i: 0 | 1) {
    const p = points[i];
    if (!p) return;
    abort();
    setValidated(false);
    patch(
      {
        editing: i,
        pan: false,
        start: rows.some((b) => b.start === p.start) ? p.start : rows.at(-2)?.start,
        field: p.field,
        price: p.price,
      },
      false,
    );
  }
  function move(delta: number) {
    if (!live || done) return;
    const item = rows[currentIndex + delta];
    if (item) patch({ start: item.start, pan: false });
    else if (delta < 0) void data.older();
  }
  function confirm() {
    if (!live || invalid || !point || document.hidden || !navigator.onLine) return;
    if (done) {
      if (validated) void validate(true);
      return;
    }
    const next = preview.length === 2 ? 2 : 1;
    patch({
      editing: next,
      points: preview,
      evidence,
      pan: false,
      price,
      start: next === 2 ? point.start : rows[Math.max(currentIndex + 1, last - 10)]?.start,
    });
  }
  const issue = changed ? "账户、品种或行情已改变，请返回核对" : data.problem || problem;
  const hint =
    issue ||
    (!ready
      ? "正在读取 " + frame + " 行情…"
      : localError ||
        (submitting || (done && !validated)
          ? "正在核对交易柱…"
          : done
            ? "点击 A 或 B 可重新选点"
            : data.paging
              ? "正在读取更早 K 线…"
              : editing === 0
                ? "点图定位，左右逐根微调"
                : "虚线预览 · 最新收盘线值 " + fmt(Number(line))));
  const fail = () => {
    setFailure(true);
    setChartReady(false);
  };
  const chart = useMemo(
    () => ({
      frame: data.loadedFrame ?? frame,
      sequence: stable ? sequence : Math.max(0, sequence - 1),
      navigated: noop,
      manual: setManual,
      focus: bar?.start,
    }),
    [sequence, stable, bar?.start, data.loadedFrame, frame],
  );
  const action = done ? "使用这条趋势线" : (points[editing] ? "更新" : "确认") + title;
  return (
    <MobileFullPage
      title="设置趋势线"
      open={open}
      dirty={dirty}
      dismissible={!submitting}
      close={() => {
        abort();
        setOpen(false);
      }}
      onClosed={props.close}
      headerActions={
        <>
          <span className="trend-symbol">{symbol}</span>
          <span className="entry-side" data-side={side}>
            {side === "buy" ? "多" : "空"}
          </span>
          <Button
            type="button"
            variant="plain"
            className="trade-edit"
            aria-label="重置"
            disabled={submitting || !allowed}
            onClick={() => setReset(true)}
          >
            <RotateCcw />
            <span>重置</span>
          </Button>
        </>
      }
    >
      <div className="trade-view trend-editor">
        <section className="trend-workspace">
          <div className="trend-frames" role="group" aria-label="图表周期">
            {frames.map((f) => (
              <Button
                key={f}
                type="button"
                variant="plain"
                aria-pressed={f === frame}
                disabled={submitting || !allowed}
                onClick={() => switchFrame(f)}
              >
                {f}
              </Button>
            ))}
            <Button
              type="button"
              variant="plain"
              aria-label="自适应价格轴"
              aria-pressed={manual}
              onClick={() => controls.current?.auto?.()}
            >
              <Maximize />
            </Button>
            <Button
              type="button"
              variant="plain"
              disabled={done || !live}
              aria-pressed={!!pan}
              aria-label={pan ? "恢复十字线" : "平移图表"}
              onClick={() => patch({ pan: !pan }, false)}
            >
              {pan ? <Crosshair /> : <Hand />}
            </Button>
          </div>
          <div className="trend-meta">
            <span>{bar ? local(bar.start) + " · " + displayOffset(bar.start) : frame}</span>
            <span>{done ? "已确认两点" : pan ? "平移中 · 点十字线恢复" : "选择" + title}</span>
          </div>
          <div
            className="trade-plot"
            aria-busy={!ready}
            data-base-ui-swipe-ignore
            role="group"
            tabIndex={0}
            aria-label="趋势线图表"
            data-rows={rows.length}
            data-current={currentIndex}
            onKeyDown={(e) => {
              if (!live || done) return;
              if (e.key === "ArrowLeft" || e.key === "ArrowRight") move(e.key === "ArrowLeft" ? -1 : 1);
              else if (e.key === "Home" || e.key === "End")
                patch({ start: rows[e.key === "Home" ? 0 : last].start, pan: false });
              else return;
              e.preventDefault();
            }}
          >
            {rows.length > 0 && !failure && (
              <ChartBoundary key={retryChart} onFailure={fail} fallback={null}>
                <CandleSurface
                  anchor
                  bars={rows}
                  digits={digits}
                  entry={chart}
                  controls={controls}
                  levels={[]}
                  editing={{
                    // A gap invalidates the projection, not the confirmed anchors.
                    anchors: stable ? (invalid ? points : preview) : undefined,
                    candidate: done || invalid ? undefined : editing,
                    view: draft.view,
                    ready: () => setChartReady(true),
                  }}
                  points={stable && !invalid && !span ? preview : undefined}
                  cursor={!done && !pan && bar ? { bar, price: price ? +price : +bar.close } : undefined}
                  select={(c) => {
                    if (c && live && !pan && !done) patch({ start: c.bar.start });
                  }}
                  fail={fail}
                  older={live && !data.paging ? data.older : undefined}
                />
              </ChartBoundary>
            )}
            {(failure || !ready || !chartReady) && (
              <div className="trend-wait">
                {failure ? (
                  <Button
                    type="button"
                    variant="secondary"
                    onClick={() => {
                      setFailure(false);
                      setRetryChart(retryChart + 1);
                    }}
                  >
                    图表加载失败 · 重试
                  </Button>
                ) : !issue ? (
                  <span>{ready ? "正在加载图表…" : "正在读取 " + frame + "…"}</span>
                ) : (
                  issue
                )}
              </div>
            )}
          </div>
        </section>
        <section className="trend-dock">
          <div className="trend-anchors">
            {([0, 1] as const).map((i) => {
              const p = preview[i];
              return (
                <Button
                  type="button"
                  variant="plain"
                  key={i}
                  disabled={!points[i] || !live}
                  aria-label={i ? "终点 B" : "起点 A"}
                  aria-pressed={editing === i}
                  onClick={() => select(i)}
                >
                  <b>{i ? "B" : "A"}</b>
                  <span>
                    {i ? "终点" : "起点"}
                    <strong>{p ? fmt(+p.price) : "待选"}</strong>
                  </span>
                  <small>{p ? local(p.start) : i ? "确认起点后选择" : "请选择交易柱"}</small>
                </Button>
              );
            })}
          </div>
          {done ? (
            <div className="trend-review">
              <div>
                最新收盘线值<strong>{fmt(Number(line))}</strong>
              </div>
              <div>
                {labels[props.module]}条件
                <strong>
                  {frame} {props.summary}
                </strong>
              </div>
            </div>
          ) : (
            <>
              <div className="trend-steps">
                <Step
                  key={frame + "prev"}
                  delta={-1}
                  move={move}
                  disabled={!live || (currentIndex <= 0 && data.earliest)}
                />
                <span>{bar ? local(bar.start) : "—"}</span>
                <Step key={frame + "next"} delta={1} move={move} disabled={!live || currentIndex >= last} />
                <Button
                  type="button"
                  variant="plain"
                  disabled={!live}
                  onClick={() => {
                    controls.current?.reset(false);
                    patch({ start: rows[last].start, pan: false });
                  }}
                >
                  最新
                </Button>
              </div>
              <div className="trend-ohlc" role="group" aria-label="锚点取价">
                <div className="trend-price-pairs">
                  {[0, 2].map((start) => (
                    <div key={start}>
                      {fields.slice(start, start + 2).map(([k, name]) => (
                        <Button
                          type="button"
                          variant="plain"
                          key={k}
                          disabled={!live}
                          aria-pressed={k === field}
                          onClick={() => patch({ field: k, pan: false })}
                        >
                          {name}
                          <strong>{bar ? fmt(+bar[k]) : "—"}</strong>
                        </Button>
                      ))}
                    </div>
                  ))}
                </div>
                <Button
                  type="button"
                  variant="plain"
                  disabled={!live}
                  aria-label="手填价格"
                  aria-pressed={field === "price"}
                  onClick={() => patch({ field: "price", price, pan: false })}
                >
                  <PenLine />
                </Button>
              </div>
              {field === "price" && (
                <Input
                  autoFocus
                  aria-label="锚点价格"
                  inputMode="decimal"
                  autoComplete="off"
                  disabled={!live}
                  value={draft.price}
                  onChange={(e) => patch({ price: e.target.value })}
                />
              )}
            </>
          )}
          <div className="trend-hint" role="status" data-error={!!(issue || localError)}>
            {hint}
            {issue && allowed && (
              <Button type="button" variant="plain" onClick={data.retry}>
                刷新核对
              </Button>
            )}
          </div>
          <Button
            type="button"
            className="trend-primary"
            disabled={
              !live ||
              !!invalid ||
              !!issue ||
              data.paging ||
              (done ? !validated : !point || (!points[editing] && !!localError))
            }
            onClick={confirm}
          >
            {action}
            {done ? <Check /> : <ArrowRight />}
          </Button>
        </section>
        {reset && (
          <MobileConfirm
            title={"重置 " + frame + " 的锚点？"}
            description="只清空当前周期的选点，其他周期草稿保留。"
            actionLabel="重置"
            destructive
            onClose={() => setReset(false)}
            onAccept={() => {
              abort();
              setReset(false);
              setDirty(true);
              setValidated(false);
              setDrafts({ ...drafts, [frame]: initial([], above) });
              controls.current?.reset(false);
            }}
          />
        )}
      </div>
    </MobileFullPage>
  );
}
