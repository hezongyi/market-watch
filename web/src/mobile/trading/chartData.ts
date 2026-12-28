import type { PlanBar } from "./PlanCandleChart";
import { decimalPlaces, priceOnGrid } from "./directOpenSizing";

export type Level = {
  label: string;
  price: number;
  color: string;
  at?: number;
};
export type Cursor = { bar: PlanBar; price: number };
export type PriceField = "target" | "sl" | "tp";
export type PriceAction = { field: PriceField; label: string; value: string };

export function tickPrice(raw: string, step: string, delta = 0) {
  if (!/^\d+(\.\d+)?$/.test(raw) || !/^\d+(\.\d+)?$/.test(step) || !(+step > 0)) return "";
  const dp = decimalPlaces(step);
  if (dp > 10) return "";
  const digits = Math.max(dp, raw.split(".")[1]?.length ?? 0);
  const integer = (s: string) => {
    const [a, b = ""] = s.split(".");
    return BigInt(a + b.padEnd(digits, "0").slice(0, digits));
  };
  const tick = integer(step);
  const units = (integer(raw) + tick / 2n) / tick + BigInt(delta);
  if (units <= 0n) return "";
  const scaled = ((units * tick) / 10n ** BigInt(digits - dp)).toString().padStart(dp + 1, "0");
  const value = dp ? scaled.slice(0, -dp) + "." + scaled.slice(-dp) : scaled;
  return priceOnGrid(value, +step) ? value : "";
}

export function validBars(rows: PlanBar[]) {
  return rows.every(
    (b, i) =>
      Number.isSafeInteger(b.start) &&
      b.start % 1000 === 0 &&
      b.end > b.start &&
      (!i || rows[i - 1].start < b.start) &&
      [b.open, b.high, b.low, b.close].every(
        (p) => Number.isFinite(+p) && +p > 0 && +p >= +b.low && +p <= +b.high,
      ),
  );
}
// Only the chart may see the forming candle. ATR, triggers and picks use confirmed rows.
export function withStopCandle(rows: PlanBar[] | undefined, stop?: Partial<PlanBar>) {
  const last = rows?.at(-1);
  if (!rows || !last || !stop || stop.session_conflict) return rows;
  const { start, end, open, high, low, close } = stop;
  if (!start || !end || start < last.end || !open || !high || !low || !close) return rows;
  const candle = { start, end, open, high, low, close, source_confirmed: false, time_closed: false };
  return validBars([candle]) ? [...rows, candle] : rows;
}

export function stopReference(bars: PlanBar[], stop: Partial<PlanBar> | undefined, side?: string) {
  const field = side === "buy" ? "low" : "high";
  if (!stop || !(Number(stop[field]) > 0)) return;
  return bars.find(b => b.start === stop.start && b.end === stop.end &&
    !b.session_conflict && +b[field] === Number(stop[field]))?.start;
}

export function signature(b: PlanBar) {
  return JSON.stringify([
    b.start,
    b.end,
    b.open,
    b.high,
    b.low,
    b.close,
    b.session_conflict,
    b.complete,
    b.observed_minutes,
    b.source_confirmed,
    b.time_closed,
  ]);
}

export function selectableBar(row: PlanBar) {
  return (
    row.source_confirmed &&
    row.time_closed !== false &&
    !row.session_conflict &&
    row.end <= Date.now() &&
    validBars([row])
  );
}

export type PricePick = {
  context: string;
  viewFrame?: string;
  verified?: { frame: string; revision: string; bar: PlanBar };
  field: PriceField;
  price: string;
  bar: PlanBar;
  mode: "open" | "high" | "low" | "close" | "cursor";
};
export type ApplyPick = (pick: PricePick) => boolean;

// Validate again against the receiving form. Historical picks may predate its 512-row window.
export function acceptsPick(
  pick: PricePick,
  context: string,
  tick: string | undefined,
  rows?: PlanBar[],
) {
  const { bar, price, mode } = pick;
  if (!tick || context !== pick.context || !selectableBar(bar) || tickPrice(price, tick) !== price)
    return false;
  if (mode !== "cursor" && tickPrice(bar[mode], tick) !== price) return false;
  if (rows && (!rows.length || bar.start >= rows[0].start)) {
    const current = rows.find((row) => row.start === bar.start);
    if (!current || signature(current) !== signature(bar) || !selectableBar(current)) return false;
  }
  return true;
}
export function trendConflict(bars: PlanBar[], start: number | undefined) {
  return start !== undefined && bars.some((b) => b.start >= start && b.session_conflict);
}

export function anchorMatches(row: PlanBar, point: import("./trading").ExitLinePoint) {
  return (
    row.start === point.start &&
    Number(point.price) > 0 &&
    Number.isFinite(+point.price) &&
    (point.field === "price" || Number(row[point.field]) === Number(point.price))
  );
}

// Outside the original window an independently fetched same-frame observation is mandatory.
export function acceptsEntryPick(
  pick: PricePick,
  context: string,
  tick: string | undefined,
  rows: PlanBar[],
  frame: string,
  revision: string,
) {
  if (!pick.viewFrame || !rows.length) return false;
  if (pick.viewFrame === frame && pick.bar.start >= rows[0].start)
    return acceptsPick(pick, context, tick, rows);
  const proof = pick.verified;
  return (
    !!proof &&
    proof.frame === pick.viewFrame &&
    proof.revision === revision &&
    signature(proof.bar) === signature(pick.bar) &&
    acceptsPick(pick, context, tick, [proof.bar])
  );
}

// A tail update must overlap the confirmed window. Never stitch across a missing page.
export function refreshEntryWindow(current: PlanBar[], tail: PlanBar[]) {
  const last = current.at(-1);
  if (!last || !tail.length || !validBars(tail) || tail.at(-1)!.start < last.start) return;
  const start = current.findIndex((b) => b.start >= tail[0].start);
  if (start < 0) return;
  const rows = current.slice(0, start).concat(tail.filter((b) => b.start >= current[0].start));
  if (!validBars(rows)) return;
  return rows.length === current.length &&
    rows.every((b, i) => signature(b) === signature(current[i]))
    ? current
    : rows;
}

// Snap trailing zeroes for display only. A manual anchor must already be on
// the contract's grid, including instruments whose tick isn't a power of ten.
export function anchorPrice(raw: string, tick: string) {
  if (!priceOnGrid(raw, +tick)) return "";
  const price = tickPrice(raw,tick);
  const normalize = (value: string) => {
    const [whole, fraction=""] = value.split(".");
    return whole.replace(/^0+(?=\d)/,"")+"."+fraction.replace(/0+$/,"");
  };
  return price && normalize(price)===normalize(raw) ? price : "";
}

export function selectableTrendBar(bar: PlanBar) {
  const observed = bar.complete === false && bar.time_closed === true &&
    bar.end - bar.start > 60_000 && (bar.observed_minutes ?? 0) > 0;
  return (bar.complete === true || observed) && selectableBar(bar);
}

export function lineProblem(
  rows: PlanBar[], points: import("./trading").ExitLinePoint[], tick: string,
  evidence: (string | undefined)[] = [],
) {
  if (points.length!==2 || points[0].start>=points[1].start) return "终点 B 须晚于起点 A";
  for (const [i,point] of points.entries()) {
    const row=rows.find(b=>b.start===point.start);
    if (!row || !anchorMatches(row,point) || !anchorPrice(point.price,tick) ||
        (evidence[i] && signature(row)!==evidence[i]))
      return (i ? "终点 B" : "起点 A")+" 行情或价格已变化，请重选";
  }
  if (rows.some(b=>b.start>=points[0].start && !selectableTrendBar(b)))
    return "从 A 到最新收盘有未确认或冲突的 K 线";
  return "";
}
