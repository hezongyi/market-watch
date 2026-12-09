import { useEffect, useMemo, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import MobileSelect from "../MobileSelect";
import { displayTime } from "../displayTime";
import { trading, type EquityDay, type EquityHistory, type EquityPeriod, type TradingSession } from "./trading";

const DAY = 86_400_000;
const shortDay = new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric", timeZone: "UTC" });
const money = new Intl.NumberFormat(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
type Point = Pick<EquityDay, "day" | "as_of" | "source" | "reason"> & {
  real: number | null; equity: number | null; average: number | null;
};

function points(history?: EquityHistory): Point[] {
  if (!history) return [];
  const result: Point[] = [];
  const window: { day: number; value: number }[] = [];
  let sum = 0;
  const first = history.items.find(row => row.real_equity != null)?.day;
  for (const row of history.items) {
    const real = row.real_equity == null ? null : Number(row.real_equity);
    while (window.length && window[0].day <= row.day - 7 * DAY) sum -= window.shift()!.value;
    if (real != null) {
      window.push({ day: row.day, value: real });
      sum += real;
    }
    if (row.day >= history.start) result.push({
      day: row.day, as_of: row.as_of, source: row.source, reason: row.reason, real,
      equity: row.equity == null ? null : Number(row.equity),
      average: real != null && first != null && row.day - first >= 6 * DAY && window.length >= 2 ? sum / window.length : null,
    });
  }
  return result;
}

function linePaths(data: Point[], series: "equity" | "real" | "average", x: (day: number) => number, y: (value: number) => number) {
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
      if (next?.[series] == null || next.day - point.day !== DAY) paths[point.source] += "M" + coordinate + "l0.01 0 ";
    }
    previous = point;
  }
  if (area && previous) paths.area += area + `L${x(previous.day)} 112 L${start} 112 Z`;
  return paths;
}

function Plot({ data, average, currency, active }: { data: Point[]; average: boolean; currency: string; active: boolean }) {
  const [selected, setSelected] = useState<number>();
  const last = data.at(-1);
  const values = data.flatMap(point => [point.real, point.equity, average ? point.average : null].filter((value): value is number => value !== null));
  if (!last || !values.length) return <p className="equity-chart-empty">等待首条有效权益记录</p>;
  const low = Math.min(...values), high = Math.max(...values);
  const pad = Math.max((high - low) * .1, Math.abs(high) * .0001, .01);
  const first = data[0].day, span = last.day - first;
  const x = (day: number) => span ? +(4 + (day - first) / span * 292).toFixed(2) : 150;
  const y = (value: number) => +(105 - (value - low + pad) / (high - low + 2 * pad) * 99).toFixed(2);
  const real = linePaths(data, "real", x, y);
  const broker = linePaths(data, "equity", x, y);
  const averagePaths = average ? linePaths(data, "average", x, y) : null;
  const detail = data.find(point => point.day === selected);
  const amount = (value: number | null) => value == null ? "—" : money.format(value) + " " + currency;
  return <>
    <div className="equity-plot">
      <div className="equity-plot-surface">
        <svg viewBox="0 0 300 114" preserveAspectRatio="none" aria-label={`逐日权益，${currency}，最高 ${money.format(high)}，最低 ${money.format(low)}`} role="img">
          {[7, 56, 105].map(y => <line key={y} x2="300" y1={y} y2={y} className="equity-grid" />)}
          <path d={real.area} className="equity-area" />
          <path d={broker.estimated} className="equity-line broker estimated" />
          <path d={broker.observed} className="equity-line broker observed" />
          <path d={real.estimated} className="equity-line real estimated" />
          <path d={real.observed} className="equity-line real observed" />
          {averagePaths && <path d={averagePaths.estimated + averagePaths.observed} className="equity-line average" />}
          {detail && <line x1={x(detail.day)} x2={x(detail.day)} y1="4" y2="110" className="equity-cursor" />}
        </svg>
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
      <span className="equity-axis"><span>{money.format(high)}</span>{high !== low && <span>{money.format(low)}</span>}</span>
    </div>
    <div className="equity-dates"><span>{shortDay.format(first)}</span><span>{shortDay.format(last.day)}</span></div>
    {detail && <div className="equity-day-detail" aria-live="polite">
      <p><strong>{shortDay.format(detail.day)}</strong>
        <span>{detail.source === "estimated" ? "历史估算" : "券商实测"} · {displayTime(detail.as_of, true)}</span></p>
      <dl>
        <div><dt>真实权益</dt><dd>{amount(detail.real)}</dd></div>
        <div><dt>账户权益</dt><dd>{amount(detail.equity)}</dd></div>
      </dl>
      {detail.real == null && <small>{detail.reason || "当日真实权益缺失"}</small>}
    </div>}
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
  const [historyYears, setHistoryYears] = useState<number[]>([]);
  const years = [...new Set([year, ...historyYears])].sort((a, b) => b - a);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    setError("");
    void trading.history(accountId, period, chosenYear, controller.signal).then(data => {
      if (controller.signal.aborted) return;
      session.histories.set(cacheKey, data);
      updated(n => n + 1);
      setHistoryYears(data.years);
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => controller.abort();
  }, [active, session, cacheKey, accountId, period, chosenYear, hour, complete, refresh, retry]);
  const data = useMemo(() => points(result), [result]);
  const estimated = data.some(point => point.source === "estimated");
  return <section className="equity-history" aria-label="权益趋势">
    <header><h2>权益趋势</h2><div className="equity-periods" aria-label="趋势时间范围">
      {(["7", "30", "year"] as const).map(p => <button type="button" key={p} disabled={!active} aria-pressed={period === p} onClick={() => setPeriod(p)}>
        {p === "year" ? "年度" : p + "天"}</button>)}</div></header>
    {period === "year" && <MobileSelect disabled={!active} label="查看年度" value={String(chosenYear)} items={years.map(y => ({ value: String(y), label: y + " 年" }))}
      onChange={v => setYear(Number(v))} />}
    {period === "year" && chosenYear !== year && result?.annual && <p className="equity-note">实测年度权益高点 {Number(result.annual.peak).toLocaleString()} {currency} · {displayTime(result.annual.peak_at)}</p>}
    <div className="equity-legend"><span>真实权益</span><span>账户权益</span>
      <button type="button" aria-pressed={average} onClick={() => setAverage(v => !v)}>7 日均线</button></div>
    {error && <div role="alert" className="equity-chart-empty">{error} <Button variant="ghost" onClick={() => setRetry(v => v+1)}>重试</Button></div>}
    {!result ? <div className="equity-chart-empty" aria-busy={active}>{active ? "" : "等待连接"}</div>
      : <Plot key={cacheKey} data={data} average={average} currency={currency} active={active} />}
    {data.length > 0 && <div className="equity-source">{estimated && <span>虚线为历史估算</span>}<span>按 UTC 日期</span></div>}
    {result && average && !data.some(p => p.average != null) && <p className="equity-note">有一周记录后显示最近 7 天的均线。</p>}
  </section>;
}
