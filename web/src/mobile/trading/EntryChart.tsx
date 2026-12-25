import { useState } from "react";
import { ChartCandlestick, Maximize2, Pencil } from "lucide-react";
import MobileSheet from "../MobileSheet";
import { displayTime } from "../displayTime";
import { trendAt, type PlanBar } from "./PlanCandleChart";
import type { EntryPreview } from "./entryPreview";
import type { ExitLinePoint } from "./trading";

type Props = {
  bars?: PlanBar[];
  timeframe: string;
  symbol: string;
  side: string;
  preview: EntryPreview;
  points?: ExitLinePoint[];
  pick?: () => void;
};

function Plot({ bars, preview, points, large = false }: Props & { large?: boolean }) {
  if (!bars?.length) return null;
  const rows = bars.slice(-36);
  const first = bars.length - rows.length;
  const { entry, stop, take, digits } = preview;
  const levels = [
    { price: entry, label: points ? "参考" : "入场", color: "var(--accent)" },
    { price: stop, label: "止损", color: "var(--down)" },
    { price: take, label: "止盈", color: "var(--up)" },
  ]
    .filter((l) => l.price > 0 && Number.isFinite(l.price))
    .sort((a, b) => b.price - a.price);
  const marks = points?.map((p) => bars.findIndex((bar) => bar.start === p.start)) ?? [];
  const start = Math.max(first, marks[0] ?? first);
  const from = points && trendAt(bars, points, start);
  const prices = rows.flatMap((row) => [Number(row.low), Number(row.high)]).concat(levels.map((l) => l.price));
  if (from != null) prices.push(from);
  const low = Math.min(...prices),
    high = Math.max(...prices);
  if (!Number.isFinite(low + high)) return null;
  const h = large ? 206 : 86;
  const x = (index: number) => 4 + ((index - first) * 210) / Math.max(1, rows.length - 1);
  const y = (price: number) => (high === low ? h / 2 : 12 + ((high - price) / (high - low)) * (h - 24));
  let bottom = -10;
  return (
    <svg viewBox={"0 0 320 " + h} className="entry-plot" role="img" aria-label="已收盘 K 线与入场参考价">
      {[1, 2, 3, 4].map((i) => (
        <path key={i} d={"M0 " + (h * i) / 5 + "H320"} stroke="var(--line)" opacity=".45" />
      ))}
      {rows.map((bar, i) => {
        const color = +bar.close >= +bar.open ? "var(--up)" : "var(--down)";
        const center = x(i + first),
          top = y(+bar.open),
          end = y(+bar.close);
        return (
          <g key={bar.start}>
            <line x1={center} x2={center} y1={y(+bar.high)} y2={y(+bar.low)} stroke={color} />
            <rect
              x={center - 2}
              y={Math.min(top, end)}
              width="4"
              height={Math.max(1.3, Math.abs(end - top))}
              rx=".6"
              fill={color}
            />
          </g>
        );
      })}
      {from != null && Number.isFinite(entry) && (
        <g stroke="var(--accent)" strokeWidth="1.6">
          <line x1={x(start)} y1={y(from)} x2={x(bars.length - 1)} y2={y(entry)} />
          {marks.map(
            (m, i) =>
              m >= first && (
                <circle key={m} cx={x(m)} cy={y(Number(points![i].price))} r="3" fill="var(--bg)" />
              ),
          )}
        </g>
      )}
      {levels.map(({ price, label, color }, i) => {
        const pos = Math.min(h - 10 - 21 * (levels.length - i - 1), Math.max(bottom + 21, y(price)));
        bottom = pos;
        return (
          <g key={label} fill={color}>
            <path
              d={"M0 " + y(price) + "H218L223 " + pos}
              stroke={color}
              strokeDasharray="4 3"
              opacity=".8"
              fill="none"
            />
            <rect x="224" y={pos - 9.5} width="96" height="19" rx="5" fillOpacity=".14" />
            <text x="272" y={pos + 4} textAnchor="middle" fontSize="11.5">
              {label} {price.toFixed(digits)}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

export default function EntryChart(props: Props) {
  const [expanded, setExpanded] = useState(false);
  const { bars, symbol, preview, timeframe, side, pick } = props;
  const { quote, reference, atr } = preview;
  if (!symbol) return null;
  const buying = side === "buy";
  const price = quote && (buying ? quote.ask : quote.bid);
  return (
    <>
      <button
        type="button"
        className="entry-chart"
        data-stale={!quote || undefined}
        disabled={!bars?.length && !pick}
        onClick={pick ?? (() => setExpanded(true))}
        aria-label={pick ? "打开趋势线编辑器" : "放大价格预览"}
      >
        <span className="entry-chart-meta">
          <ChartCandlestick size={16} />
          自建 · {timeframe}
          <strong>
            {price ? (buying ? "Ask " : "Bid ") + Number(price).toFixed(preview.digits) : "等待报价"}
          </strong>
          {pick ? <Pencil size={14} /> : <Maximize2 size={14} />}
        </span>
        {bars?.length ? (
          <Plot {...props} />
        ) : (
          <span className="entry-no-bars">{bars ? "暂无已确认 K 线" : "正在读取 K 线…"}</span>
        )}
      </button>
      <MobileSheet
        title={symbol + " · " + timeframe + " 价格预览"}
        open={expanded}
        close={() => setExpanded(false)}
        className="trading-sheet"
      >
        {expanded && (
          <div className="entry-chart-detail">
            <Plot {...props} large />
            {reference && <p>自建行情 · 参考柱收盘 {displayTime(reference)}</p>}
            {atr && <p>参考 ATR14 · {Number(atr.toPrecision(6))}</p>}
            <p className="more-description">按已确认 K 线试算，实际入场以审阅和执行时的核算为准。</p>
          </div>
        )}
      </MobileSheet>
    </>
  );
}
