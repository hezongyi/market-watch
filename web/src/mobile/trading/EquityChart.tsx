import { useEffect, useId, useMemo, useState } from "react";
import { Check, ChevronDown, Info } from "lucide-react";
import MobileSheet from "../MobileSheet";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { displayTime } from "../displayTime";
import { trading, type EquityDay, type EquityHistory, type EquityPeriod, type TradingSession } from "./trading";

const DAY = 86_400_000;
const shortDay = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric", timeZone: "UTC" });
const money = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
type Point = Pick<EquityDay, "day" | "as_of" | "source" | "reason"> & {
  real: number | null; equity: number | null;
};

function points(history?: EquityHistory): Point[] {
  if (!history) return [];
  return history.items.filter(row => row.day >= history.start).map(row => ({
    ...row,
    real: row.real_equity == null ? null : Number(row.real_equity),
    equity: row.realized_pl != null ? Number(row.realized_pl) : row.equity == null ? null : Number(row.equity),
  }));
}

function linePaths(data: Point[], series: "equity" | "real", x: (day: number) => number, y: (value: number) => number) {
  const paths = { observed: "", estimated: "", area: "" };
  let previous: Point | undefined;
  let start = 0;
  let area = "";
  let previousStyle: Point["source"] | undefined;
  for (const [index, point] of data.entries()) {
    const value = point[series];
    if (!previous || point.day - previous.day !== DAY || value == null) {
      if (area && previous) paths.area += area + `L${x(previous.day)} 112 L${start} 112 Z `;
      previous = undefined;
      previousStyle = undefined;
      area = "";
    }
    if (value == null) continue;
    const at = x(point.day);
    const coordinate = `${at} ${y(value)} `;
    if (previous) {
      const style = point.source === "estimated" || previous.source === "estimated" ? "estimated" : "observed";
      if (style !== previousStyle) paths[style] += `M${x(previous.day)} ${y(previous[series]!)} `;
      paths[style] += "L" + coordinate;
      previousStyle = style;
      area += "L" + coordinate;
    } else {
      start = at;
      area = "M" + coordinate;
      const next = data[index + 1];
      if (next?.[series] == null || next.day - point.day !== DAY) paths[point.source === "workbook" ? "observed" : point.source] += "M" + coordinate + "l0.01 0 ";
    }
    previous = point;
  }
  if (area && previous) paths.area += area + `L${x(previous.day)} 112 L${start} 112 Z`;
  return paths;
}

function Plot({ data, currency, active }: { data: Point[]; currency: string; active: boolean }) {
  const gradient = useId();
  const [selected, setSelected] = useState<number>();
  const last = data.at(-1);
  const values = data.flatMap(point => [point.real, point.equity].filter((value): value is number => value !== null));
  if (!last || !values.length) return <p className="equity-chart-empty">{last?.source==="workbook" ? "该账户暂无可用的已实现盈亏" : "等待首条有效权益记录"}</p>;
  const low = Math.min(...values), high = Math.max(...values);
  const pad = Math.max((high - low) * .1, Math.abs(high) * .0001, .01);
  const first = data[0].day, span = last.day - first;
  const x = (day: number) => span ? +(4 + (day - first) / span * 292).toFixed(2) : 150;
  const y = (value: number) => +(105 - (value - low + pad) / (high - low + 2 * pad) * 99).toFixed(2);
  const real = linePaths(data, "real", x, y);
  const broker = linePaths(data, "equity", x, y);
  const ticks = [...new Set([first, ...(span >= 14 * DAY ? [first + Math.round(span / (2 * DAY)) * DAY] : []), last.day])];
  const levels = high === low ? [high] : [high, (high + low) / 2, low];
  const axisMoney = new Intl.NumberFormat(undefined, { maximumFractionDigits: high - low < 2 ? 2 : 0 });
  const detail = data.find(point => point.day === selected);
  const focus = detail ?? last;
  const amount = (value: number | null) => value == null ? "—" : money.format(value) + " " + currency;
  return <>
    <div className="equity-plot">
      <div className="equity-plot-surface">
        <svg viewBox="0 0 300 114" preserveAspectRatio="none" aria-label={`逐日账户记录，${currency}，最高 ${money.format(high)}，最低 ${money.format(low)}`} role="img">
          <defs><linearGradient id={gradient} x2="0" y2="1" gradientUnits="objectBoundingBox">
            <stop offset="0%" stopColor="var(--accent)" stopOpacity=".18" />
            <stop offset="100%" stopColor="var(--accent)" stopOpacity=".015" />
          </linearGradient></defs>
          {levels.map(value =>
            <line key={value} x1="4" x2="296" y1={y(value)} y2={y(value)} className="equity-grid" />)}
          <path d={real.area || broker.area} fill={`url(#${gradient})`} />
          <path d={broker.estimated} className="equity-line broker estimated" />
          <path d={broker.observed} className="equity-line broker observed" />
          <path d={real.estimated} className="equity-line real estimated" />
          <path d={real.observed} className="equity-line real observed" />

          {detail && <line x1={x(detail.day)} x2={x(detail.day)} y1="4" y2="110" className="equity-cursor" />}
        </svg>
        {(["equity", "real"] as const).map(series => {
          const value = focus[series];
          return value == null ? null : <i key={series} className={`equity-marker ${series}`} aria-hidden="true"
            style={{left: x(focus.day) / 300 * 100 + "%", top: y(value) / 114 * 100 + "%"}} />;
        })}
        <button type="button" className="equity-point-picker" aria-label="查看每日权益，使用左右方向键切换日期"
          aria-expanded={Boolean(detail)} disabled={!active}
          onClick={event => {
            if (event.detail === 0) {
              setSelected(detail ? undefined : last.day);
              return;
            }
            const rect = event.currentTarget.getBoundingClientRect();
            const at = (event.clientX - rect.left) / rect.width * 300;
            const nearest = data.reduce((closest, point) =>
              Math.abs(x(point.day) - at) < Math.abs(x(closest.day) - at) ? point : closest);
            setSelected(nearest.day === selected ? undefined : nearest.day);
          }}
          onKeyDown={event => {
            if (event.key === "Escape") setSelected(undefined);
            if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
            event.preventDefault();
            const index = detail ? data.indexOf(detail) : data.length - 1;
            const next = index + (event.key === "ArrowLeft" ? -1 : 1);
            setSelected(data[Math.min(data.length - 1, Math.max(0, next))].day);
          }} />
      </div>
      <div className="equity-axis">{levels.map(value =>
        <span key={value} style={{top: (y(value) / 114 * 100) + "%"}}>{axisMoney.format(value)}</span>)}</div>
      <div className="equity-dates">{ticks.map(day => <span key={day}>{shortDay.format(day)}</span>)}</div>
    </div>
    {detail && <div className="equity-day-detail" aria-live="polite">
      <p><strong>{shortDay.format(detail.day)}</strong>
        <span>{detail.source === "workbook" ? "原表 PL" : detail.source === "estimated" ? "历史估算" : "券商实测"} · {displayTime(detail.as_of, true)}</span></p>
      <dl>
        {detail.source!=="workbook"&&<div><dt>真实权益</dt><dd>{amount(detail.real)}</dd></div>}
        <div><dt>{detail.source==="workbook"?"累计已实现盈亏":"账户权益"}</dt><dd>{amount(detail.equity)}</dd></div>
      </dl>
      {detail.source!=="workbook" && detail.real == null && <small>{detail.reason || "当日真实权益缺失"}</small>}
    </div>}
  </>;
}

export default function EquityChart({ session, accountId, accountIds, currency, active, year, hour, complete, refresh, archived=false }: {
  archived?:boolean; session: TradingSession; accountId: string; accountIds?: string[]; currency: string; active: boolean; year: number; hour: number; complete: boolean; refresh: number;
}) {
  const [period, setPeriod] = useState<EquityPeriod>("6m"), [chosenYear, setYear] = useState(year);
  const [legendOpen, setLegendOpen] = useState(false);
  const [yearsOpen, setYearsOpen] = useState(false);
  const accountIdsKey=accountIds?.join(",")??"";
  const cacheKey = JSON.stringify([accountIdsKey || accountId, period, period === "year" ? chosenYear : null]);
  const [, updated] = useState(0);
  const result = session.histories.get(cacheKey);
  const [error, setError] = useState(""), [retry, setRetry] = useState(0);
  const [historyYears, setHistoryYears] = useState<number[]>([]);
  const years = [...historyYears].sort((a, b) => b - a);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setError("");
    void trading.history(accountId, period, chosenYear, controller.signal, accountIdsKey ? accountIdsKey.split(",") : undefined).then(data => {
      if (controller.signal.aborted) return;
      session.histories.set(cacheKey, data);
      updated(n => n + 1);
      setHistoryYears(data.years);
      if (archived && period!=="year" && data.years.length && !data.years.includes(chosenYear)) setYear(data.years[0]);
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => controller.abort();
  }, [active, session, cacheKey, accountId, accountIdsKey, period, chosenYear, hour, complete, refresh, retry]);
  const data = useMemo(() => points(result), [result]);
  const labels = { "30": "30天", "3m": "3月", "6m": "6月", year: "年度" };
  return <section className="equity-history" aria-label="权益趋势">
    <header><h2><button type="button" className="equity-legend-trigger" aria-label="权益趋势图例说明"
      aria-haspopup="dialog" aria-expanded={legendOpen} onClick={() => setLegendOpen(true)}>
      {archived?"累计已实现盈亏":"权益趋势"} <Info size={15} aria-hidden="true" />
    </button></h2><div className="equity-periods" aria-label="趋势时间范围">
      {(["30", "3m", "6m"] as const).map(p => <button type="button" key={p} disabled={!active} aria-pressed={period === p} onClick={() => setPeriod(p)}>
        {labels[p]}</button>)}
      {period === "year"
        ? <button type="button" className="equity-year-trigger" disabled={!active} aria-pressed="true"
            aria-label={`选择年度，当前为 ${chosenYear} 年`} aria-haspopup="dialog" aria-expanded={yearsOpen}
            onClick={() => setYearsOpen(true)}>{chosenYear}<ChevronDown size={14} aria-hidden="true" /></button>
        : <button type="button" disabled={!active} aria-pressed="false" onClick={() => setPeriod("year")}>{labels.year}</button>}
    </div></header>
    <MobileSheet title="选择年度" open={yearsOpen} close={() => setYearsOpen(false)}>
      {years.length ? <div className="equity-year-list" role="group" aria-label="权益数据年度">
        {years.map(value => <button type="button" key={value} aria-pressed={chosenYear === value}
          onClick={() => { setYear(value); setYearsOpen(false); }}>
          <span>{value} 年{value === year && <small>今年</small>}</span>
          {chosenYear === value && <Check size={18} aria-hidden="true" />}
        </button>)}
      </div> : <p className="equity-chart-empty">暂无年度权益数据</p>}
    </MobileSheet>
    {period === "year" && chosenYear !== year && result?.annual && <p className="equity-note">实测年度权益高点 {Number(result.annual.peak).toLocaleString()} {currency} · {displayTime(result.annual.peak_at)}</p>}
    <MobileSheet title="权益趋势图例" open={legendOpen} close={() => setLegendOpen(false)}>
      {archived ? <p>按券商日期累计原始订单簿 PL，费用和币种以来源为准。</p> : <dl className="equity-legend">
        <div><dt>真实权益</dt><dd>假设持仓和挂单都按设定止损退出，账户预计剩余的金额。</dd></div>
        <div><dt>账户权益</dt><dd>计入持仓浮动盈亏后的账户金额。</dd></div>
      </dl>}
    </MobileSheet>
    {error && <div role="alert" className="equity-chart-empty">{error} <Button variant="ghost" onClick={() => setRetry(v => v+1)}>重试</Button></div>}
    {archived && result?.items.length ? <p className="archive-asof">截至 {new Date(result.end).toISOString().slice(0,10)} · 原表 PL</p> : null}
    {!result ? <div className="equity-chart-empty" aria-busy={active}>{active ? "" : "等待连接"}</div>
      : <Plot key={cacheKey} data={data} currency={currency} active={active} />}
  </section>;
}
