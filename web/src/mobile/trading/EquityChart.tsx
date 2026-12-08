import { useEffect, useMemo, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import MobileSelect from "../MobileSelect";
import { displayTime, displayZone } from "../displayTime";
import { trading, type EquityHistory, type EquityPeriod, type TradingSession } from "./trading";

const HOUR = 3600000;
type Point = { hour: number; real: number | null; equity: number | null; average: number | null };

function points(history?: EquityHistory): Point[] {
  if (!history) return [];
  const result: Point[] = [];
  const window: { hour: number; value: number }[] = [];
  let sum = 0;
  const first = history.items.find(row => row.real_equity != null)?.hour;
  for (const row of history.items) {
    const real = row.real_equity == null ? null : Number(row.real_equity);
    while (window.length && window[0].hour <= row.hour - 168 * HOUR) sum -= window.shift()!.value;
    if (real != null) {
      window.push({ hour: row.hour, value: real }); sum += real;
    }

    if (row.hour >= history.start) result.push({ hour: row.hour, real,
      equity: row.equity == null ? null : Number(row.equity), average: real != null && first != null && row.hour-first >= 167*HOUR && window.length >= 2 ? sum / window.length : null });
  }
  return result;
}

function Plot({ data, average, currency }: { data: Point[]; average: boolean; currency: string }) {
  const [selected, setSelected] = useState<number>();
  const last = data.at(-1);
  const focus = data.find(p => p.hour === selected) || last;
  const values = data.flatMap(p => [p.real, p.equity, average ? p.average : null].filter((n): n is number => n !== null));
  if (!last || !focus || !values.length) return <p className="equity-chart-empty">等待首条有效小时记录</p>;
  const low = Math.min(...values), high = Math.max(...values);
  const pad = Math.max((high - low) * .1, Math.abs(high) * .0001, .01);
  const first = data[0].hour, span = last.hour - first;
  const x = (hour: number) => span ? 4 + (hour - first) / span * 292 : 150;
  const y = (v: number) => 105 - (v - low + pad) / (high - low + 2 * pad) * 99;
  function paths(key: "equity" | "real" | "average", area = false) {
    const lines: string[] = [];
    let line = "", start = 0, end = 0, previous = 0;
    function finish() {
      if (line) lines.push(area ? `${line} L${end} 112 L${start} 112 Z` : line);
      line = "";
    }
    for (const point of data) {
      const value = point[key];
      if (point.hour !== previous + HOUR || value == null) finish();
      previous = point.hour;
      if (value == null) continue;
      end = +x(point.hour).toFixed(1);
      if (!line) start = end;
      line += `${line ? "L" : "M"}${end} ${y(value).toFixed(1)} `;
      // A round-capped segment also renders a single isolated hourly observation.
      if (start === end) line += `l0.01 0 `;
    }
    finish();
    return lines.join(" ");
  }
  function selectAt(fraction: number) {
    const time = first + Math.max(0, Math.min(1, fraction)) * span;
    setSelected(data.reduce((a, b) => Math.abs(a.hour-time) <= Math.abs(b.hour-time) ? a : b).hour);
  }
  const fmt = (v: number | null) => v == null ? "—" : v.toLocaleString(undefined, {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const date = (t: number) => new Intl.DateTimeFormat("zh-CN", {month: "numeric", day: "numeric", timeZone: displayZone()}).format(t);
  return <>
    <div className="equity-plot">
      <svg viewBox="0 0 300 114" preserveAspectRatio="none" aria-label={`权益趋势，${currency}，最高 ${fmt(high)}，最低 ${fmt(low)}`} role="img"
        onPointerDown={e => {const box = e.currentTarget.getBoundingClientRect(); selectAt((e.clientX-box.left)/box.width);}}>
        {[7, 56, 105].map(y => <line key={y} x2="300" y1={y} y2={y} className="equity-grid" />)}
        <path d={paths("real", true)} className="equity-area" />
        <path d={paths("equity")} className="equity-line broker" />
        <path d={paths("real")} className="equity-line real" />
        {average && <path d={paths("average")} className="equity-line average" />}
        {selected != null && <line x1={x(focus.hour)} x2={x(focus.hour)} y2="112" className="equity-guide" />}
      </svg>
      <span className="equity-axis"><span>{fmt(high)}</span>{high !== low && <span>{fmt(low)}</span>}</span>
    </div>
    <div className="equity-dates"><span>{date(first)}</span><span>{date(last.hour)}</span></div>
    <details className="equity-values" open={selected != null || undefined} onToggle={e => { if (!e.currentTarget.open) setSelected(undefined); }}>
      <summary>逐时数据 · {displayTime(focus.hour)}</summary>
      {data.length > 1 && <input aria-label="选择小时记录" type="range" min="0" max={data.length-1}
        value={data.indexOf(focus)} onChange={e => setSelected(data[Number(e.target.value)].hour)} />}
      <p>真实权益 {fmt(focus.real)} · 账户权益 {fmt(focus.equity)} {currency}</p>
      {average && <p>7 日均线 {fmt(focus.average)}</p>}
    </details>
  </>;
}

export default function EquityChart({ session, accountId, currency, active, year, hour, complete, refresh }: {
  session: TradingSession; accountId: string; currency: string; active: boolean; year: number; hour: number; complete: boolean; refresh: number;
}) {
  const [period, setPeriod] = useState<EquityPeriod>("30"), [chosenYear, setYear] = useState(year);
  const cacheKey = JSON.stringify([accountId, period, period === "year" ? chosenYear : null]);
  const [average, setAverage] = useState(false), [, updated] = useState(0);
  const result = session.histories.get(cacheKey);
  const [error, setError] = useState(""), [retry, setRetry] = useState(0);
  const [years, setYears] = useState([year]);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setError("");
    void trading.history(accountId, period, chosenYear, controller.signal).then(data => {
      if (!controller.signal.aborted) { session.histories.set(cacheKey, data); updated(n => n + 1); setYears(Array.from(new Set([year, ...data.years]))); }
    }).catch(e => {if (!controller.signal.aborted) setError(errorMessage(e));});
    return () => controller.abort();
  }, [active, session, cacheKey, accountId, period, chosenYear, year, hour, complete, refresh, retry]);
  const data = useMemo(() => points(result), [result]);
  return <section className="equity-history" aria-label="权益趋势">
    <header><h2>权益趋势</h2><div className="equity-periods" aria-label="趋势时间范围">
      {(["7","30","year"] as const).map(p => <button type="button" key={p} disabled={!active} aria-pressed={period === p} onClick={() => setPeriod(p)}>
        {p === "year" ? "年度" : p + "天"}</button>)}</div></header>
    {period === "year" && <MobileSelect disabled={!active} label="查看年度" value={String(chosenYear)} items={years.map(y => ({ value: String(y), label: String(y) + " 年" }))}
      onChange={v => setYear(Number(v))} />}
    {period === "year" && chosenYear !== year && result?.annual && <p className="equity-note">当年账户权益高点 {Number(result.annual.peak).toLocaleString()} {currency} · {displayTime(result.annual.peak_at)}</p>}
    <div className="equity-legend"><span>真实权益</span><span>账户权益</span>
      <button type="button" aria-pressed={average} onClick={() => setAverage(v => !v)}>7 日均线</button></div>
    {error && <div role="alert" className="equity-chart-empty">{error} <Button variant="ghost" onClick={() => setRetry(v => v+1)}>重试</Button></div>}
    {!result ? <div className="equity-chart-empty" aria-busy={active}>{active ? "" : "等待连接"}</div>
      : <Plot key={period + chosenYear} data={data} average={average} currency={currency} />}
    {result && data.length === 1 && <p className="equity-note">已记录首个小时，下一条记录后即可连成趋势。</p>}
    {result && average && !data.some(p => p.average != null) && <p className="equity-note">积累 7 天记录后，按最近 7 天有效的小时样本计算均线。</p>}
  </section>;
}
