import {usePalette} from "../candlePalette";
import { useState } from "react";
import { ChartCandlestick, Maximize2 } from "lucide-react";
import TradeChartPage from "./TradeChartPage";
import type { PriceAction, ApplyPick } from "./chartData";
import type { CaptureSource } from "./trading";
import { displayTime } from "../displayTime";
import { trendAt, type PlanBar } from "./PlanCandleChart";
import type { EntryPreview } from "./entryPreview";
import type { ExitLinePoint } from "./trading";

type Props = {
  bars?: PlanBar[]; previous?: PlanBar[]; highlight?:number;
  timeframe: string;
  symbol: string;
  side: string;
  preview: EntryPreview;
  points?: ExitLinePoint[];
  source?: CaptureSource;
  tick?: string;
  context: string;
  online: boolean;
  actions: PriceAction[];
  apply?: ApplyPick;
  caption?: string;
  base?: string;
  loadError?: boolean;
  empty?: boolean;
  retry?: () => void;
  pick?: () => void;
};

function Plot({ bars, highlight, preview, points, large = false }: Props & { large?: boolean }) {
  const {colors}=usePalette();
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
  const prices = rows
    .flatMap((row) => [Number(row.low), Number(row.high)])
    .concat(levels.map((l) => l.price));
  if (from != null) prices.push(from);
  const low = Math.min(...prices),
    high = Math.max(...prices);
  if (!Number.isFinite(low + high)) return null;
  const h = large ? 206 : 86;
  const x = (index: number) => 4 + ((index - first) * 210) / Math.max(1, rows.length - 1);
  const y = (price: number) => (high === low ? h / 2 : 12 + ((high - price) / (high - low)) * (h - 24));
  let bottom = -10;
  return (
    <svg viewBox={"0 0 320 " + h} className="entry-plot" style={{background:colors.paper,borderRadius:8}} role="img" aria-label={highlight?"K 线与初始止损参考价":"已收盘 K 线与入场参考价"}>
      {[1, 2, 3, 4].map((i) => (
        <path key={i} d={"M0 " + (h * i) / 5 + "H320"} stroke={colors.grid} opacity=".45" />
      ))}
      {rows.map((bar, i) => {
        const color = +bar.close >= +bar.open ? colors.up : colors.down;
        const center = x(i + first),
          top = y(+bar.open),
          end = y(+bar.close);
        return (
          <g key={bar.start}>
            {bar.start===highlight&&<rect x={center-3} y={0} width="6" height={h} fill="var(--accent)" opacity=".25"/>}
            <line x1={center} x2={center} y1={y(+bar.high)} y2={y(+bar.low)} stroke={color.stroke} />
            <rect
              x={center - 2}
              y={Math.min(top, end)}
              width="4"
              height={Math.max(1.3, Math.abs(end - top))}
              rx=".6"
              stroke={color.stroke} strokeWidth={colors.outlined?1:0} fill={color.fill}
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
  const previous = !bars?.length && props.previous?.length ? props.previous : undefined;
  const buying = side === "buy";
  const price = quote && (buying ? quote.ask : quote.bid);
  return (
    <>
      <button
        type="button"
        className="entry-chart"
        data-previous={previous ? true : undefined}
        data-stale={!quote || undefined}
        disabled={!bars?.length && !props.loadError && !props.empty}
        onClick={() => (bars?.length ? setExpanded(true) : props.retry?.())}
        aria-label={props.loadError || props.empty ? "重新读取 K 线" : "放大价格预览"}
      >
        <span className="entry-chart-meta">
          <ChartCandlestick size={16} />
          {previous ? "上次行情 · 重试" : "自建"} · {timeframe}
          <strong>
            {price ? (buying ? "Ask " : "Bid ") + Number(price).toFixed(preview.digits) : "等待报价"}
          </strong>
          {!previous && <Maximize2 size={14} />}
        </span>
        {bars?.length || previous ? (
          <Plot {...props} bars={previous ?? bars} />
        ) : (
          <span className="entry-no-bars">
            {props.loadError
              ? "加载失败 · 点此重试"
              : props.empty
                ? "暂无已确认 K 线 · 点此重试"
                : "正在读取 K 线…"}
          </span>
        )}
      </button>
      {expanded && (
        <TradeChartPage
          symbol={symbol}
          frame={timeframe}
          side={side}
          bars={bars ?? []}
          source={props.source}
          points={props.points}
          online={props.online}
          tick={props.tick}
          actions={props.actions}
          apply={props.apply}
          referencePrice={preview.entry}
          context={props.context}
          caption={props.caption}
          editLine={pick}
          close={() => setExpanded(false)}
          levels={[
            {
              label: props.points ? "参考" : props.base ? "预计触发" : props.caption ? "入场" : "门槛",
              price: preview.entry,
              color: "accent",
            },
            { label: "基准", price: Number(props.base), color: "muted" },
            { label: "止损", price: preview.stop, color: "down", at:props.highlight },
            { label: "止盈", price: preview.take, color: "up" },
            { label: buying ? "Ask" : "Bid", price: side ? Number(price) : 0, color: "muted" },
          ]}
          fallback={<Plot {...props} large />}
          info={
            <>
              {(props.loadError || props.empty) && (
                <button type="button" onClick={props.retry}>
                  {props.empty ? "暂无已确认 K 线" : "读取失败"} · 重试
                </button>
              )}
              {props.highlight&&<span>止损参考 {displayTime(props.highlight,true)}</span>}
              {!props.highlight&&reference && <span>参考收盘 {displayTime(reference, true)}</span>}
              {atr && <span>ATR{preview.atrPeriod} · {Number(atr.toPrecision(6))}</span>}
              {preview.estimate?.gap && <span>止损 {preview.estimate.gap}</span>}
              {preview.estimate?.reward && <span>止盈 {preview.estimate.reward}</span>}
              {!props.actions.length && <span>规则自动计算 · 仅供查看</span>}
            </>
          }
        />
      )}
    </>
  );
}
