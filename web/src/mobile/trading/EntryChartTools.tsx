import { useTradingEnvironment } from "./environment";
import { useEffect, useState } from "react";
import { ChevronDown, ChevronRight, SlidersHorizontal } from "lucide-react";
import MobileSheet from "../MobileSheet";
import { Button } from "../components/ui/button";
import { displayLocalTime } from "../displayTime";
import { distanceSize, distanceUnit } from "./directOpenSizing";
import type { PlanBar } from "./PlanCandleChart";
import type { Level } from "./chartData";

export type EntrySpec = {
  ruleFrame: string;
  stopFrame?: string;
  stopBar?: Partial<PlanBar>;
  reference?: number;
  atr?: number;
  period?: number;
  gap?: string;
  reward?: string;
};
export type Focus = "stop" | "entry" | "latest";
export type ViewRequest = { frame: string; target?: Focus };
export type ChangeView = (frame: string, target?: Focus) => void;
// Composite sources share the timeframes exposed by chart_data.FRAMES and composite_chart.SPAN.
export const intervals: Record<string, number> = {
  M1: 1,
  M5: 5,
  M15: 15,
  M30: 30,
  H1: 60,
  H4: 240,
  D1: 1440,
  W1: 10080,
  MN: 44640,
};

export function distance(symbol: string, value: number, digits: number) {
  const size = distanceSize(symbol);
  return size === 1 && symbol !== "BTCUSD"
    ? Math.abs(value).toFixed(digits)
    : Number((Math.abs(value) / size).toFixed(2)) + " " + distanceUnit(symbol);
}
export function ChartHelp() {
  const [open, set] = useState(false);
  return (
    <>
      <Button
        variant="plain"
        size="icon"
        type="button"
        className="entry-chart-help"
        onClick={() => set(true)}
        aria-label="图表设置"
      >
        <SlidersHorizontal />
      </Button>
      <MobileSheet
        title="图表设置"
        open={open}
        close={() => set(false)}
        className="entry-help-sheet"
      >
        <p>切换看图周期不会更改入场或止损规则。图表沿用「更多」中的 K 线配色。</p>
        <p>左右拖动查看历史，双指缩放时间。拖动右侧价格刻度调整高度，双击刻度恢复自动。</p>
        <p>轻点或长按选价，再从图内任意位置拖动十字线。松手保留，轻点跳转。点十字线按钮退出。</p>
        <p>点开、高、低、收后，可用左右箭头逐根切换。点加减微调一个最小价位。</p>
        <details>
          <summary>第三方声明</summary>
          <p>
            <a href="https://www.tradingview.com/" target="_blank" rel="noopener noreferrer">
              TradingView Lightweight Charts™
            </a>{" "}
            © 2025 TradingView, Inc.
          </p>
          <a href="/chart-licenses.txt" target="_blank" rel="noopener noreferrer">
            Apache 2.0 许可与声明
          </a>
        </details>
      </MobileSheet>
    </>
  );
}
// Resolve capabilities only while the full entry chart is open. The source
// revision for actual bars continues to come from the parent plan.
export function useChartFrames(id: string | undefined, original: string) {
  const { api } = useTradingEnvironment();
  const [frames, set] = useState<string[]>();
  const [attempt, retry] = useState(0);
  useEffect(() => {
    set(undefined);
    if (!id) return;
    const controller = new AbortController();
    api<{ id: string; frames: string[] }>(
      "/market-data/resolve",
      { instrument: id, series_kind: "composite", timeframe: original },
      controller.signal,
    )
      .then((meta) => {
        if (controller.signal.aborted) return;
        if (meta.id !== id || !Array.isArray(meta.frames)) throw Error("Invalid series");
        set(Object.keys(intervals).filter((f) => meta.frames.includes(f)));
      })
      .catch(() => {
        if (!controller.signal.aborted) set([]);
      });
    return () => controller.abort();
  }, [id, original, attempt]);
  return { frames, retry: () => retry((n) => n + 1) };
}

export function FrameBar({
  available,
  frame,
  change,
  enabled,
}: {
  available: ReturnType<typeof useChartFrames>;
  frame: string;
  change: ChangeView;
  enabled: boolean;
}) {
  const [open, set] = useState(false);
  const frames = ["M15", "H1", "H4", "D1", "W1"];
  if (!frames.includes(frame)) frames[0] = frame;
  return (
    <nav className="entry-frames" aria-label="看图周期">
      {frames.map((f) => (
        <Button
          key={f}
          variant="plain"
          type="button"
          aria-label={"查看 " + f}
          aria-pressed={f === frame}
          disabled={!enabled || !available.frames?.includes(f)}
          onClick={() => change(f)}
        >
          {f}
        </Button>
      ))}
      <Button
        type="button"
        variant="plain"
        disabled={!enabled}
        aria-label={available.frames?.length === 0 ? "重新读取可用周期" : "全部看图周期"}
        onClick={() => (available.frames?.length === 0 ? available.retry() : set(true))}
      >
        {available.frames?.length === 0 ? "重试" : <ChevronDown />}
      </Button>
      <MobileSheet title="看图周期" open={open} close={() => set(false)}>
        <div className="entry-all-frames">
          {Object.keys(intervals).map((f) => (
            <Button
              key={f}
              type="button"
              variant="plain"
              disabled={!enabled || !available.frames?.includes(f)}
              aria-pressed={f === frame}
              onClick={() => {
                set(false);
                change(f);
              }}
            >
              {f}
            </Button>
          ))}
        </div>
      </MobileSheet>
    </nav>
  );
}
export function EntryLevels({
  spec,
  levels,
  digits,
  frame,
  change,
  trend,
}: {
  spec: EntrySpec;
  levels: Level[];
  digits: number;
  frame: string;
  change: ChangeView;
  trend: boolean;
}) {
  const root = spec.stopFrame;
  const first = levels.find((l) => l.color === "accent") ?? levels.find((l) => l.label === "基准");
  const stop = levels.find((l) => l.color === "down");
  const tp = levels.find((l) => l.color === "up");
  return (
    <>
      <div className="entry-levels">
        {[first, stop, tp].map((l, i) => {
          const cycle = i === 0 ? spec.ruleFrame : i === 1 ? root : undefined;
          const label = i === 0 ? (first?.label ?? "入场") : i === 1 ? "止损" : "止盈";
          return (
            <button
              key={label}
              type="button"
              disabled={!cycle}
              onClick={() => cycle && change(cycle, i === 0 ? "entry" : "stop")}
            >
              <span>
                {label}
                {cycle && (
                  <>
                    {" "}
                    · {cycle}
                    <ChevronRight size={13} />
                  </>
                )}
              </span>
              <strong style={{ color: l ? "var(--" + l.color + ")" : undefined }}>
                {l ? l.price.toFixed(digits) : "—"}
              </strong>
            </button>
          );
        })}
      </div>
      <div className="trade-info">
        {trend && frame !== spec.ruleFrame ? (
          <button type="button" onClick={() => change(spec.ruleFrame, "entry")}>
            返回 {spec.ruleFrame} 查看趋势线
          </button>
        ) : trend && spec.reference ? (
          <span>参考收盘 {displayLocalTime(spec.reference)}</span>
        ) : (
          <>
            {spec.atr && (
              <button type="button" onClick={() => change(spec.ruleFrame, "entry")}>
                ATR{spec.period} · {spec.ruleFrame}
              </button>
            )}
            {spec.gap && <span>止损 {spec.gap}</span>}
            {spec.reward && <span>预计盈利 {spec.reward}</span>}
            {!spec.atr && !spec.gap && !spec.reward && <span>轻点图表查看价格</span>}
          </>
        )}
      </div>
    </>
  );
}
