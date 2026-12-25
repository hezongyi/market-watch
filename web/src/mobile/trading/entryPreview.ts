import { useEffect, useState } from "react";
import {
  decimalPlaces,
  distanceSize,
  distanceUnit,
  dollarTick,
  fresh,
  priceOnGrid,
} from "./directOpenSizing";
import { trendAt, type PlanBar } from "./PlanCandleChart";
import { readBars } from "./planBars";
import type { Account, CaptureSource, ExitLinePoint } from "./trading";

export type EntryMode = "pending" | "capture" | "trend" | "sma20_v1";
type Inputs = {
  account: Account;
  symbol: string;
  side: "buy" | "sell" | "";
  mode: EntryMode;
  timeframe: string;
  points: ExitLinePoint[];
  target: string;
  sl: string;
  tp: string;
  offset: boolean;
  multiplier: string;
  above: boolean;
  onClose: boolean;
  deviation: string;
  budget: boolean;
  lots: string;
  loss: string;
  risk: string;
  groupLimit?: string;
  online: boolean;
};

export function useEntryBars(source: CaptureSource | undefined, timeframe: string, first?: number) {
  const [page, setPage] = useState<{ key: string; bars: PlanBar[]; failed: boolean }>();
  const [attempt, setAttempt] = useState(0);
  const key = JSON.stringify([source?.composite_id, source?.revision_id, source?.calendar, timeframe, first]);
  const id = source?.composite_id,
    revision = source?.revision_id,
    calendar = source?.calendar;
  useEffect(() => {
    if (!id || id.startsWith("mt4-btc:") || !revision || !calendar) return;
    const controller = new AbortController();
    let timer: number;
    async function load() {
      let bars: PlanBar[] = [];
      let failed = false;
      try {
        let before = Date.now();
        while (!controller.signal.aborted) {
          const part = await readBars(
            { composite_id: id!, revision_id: revision!, calendar: calendar!, timeframe },
            before,
            controller.signal,
          );
          if (!part.length || part[0].start >= before) break;
          bars = part.concat(bars);
          before = part[0].start;
          if (!first || before <= first) break;
        }
      } catch {
        failed = true;
        bars = [];
      }
      if (controller.signal.aborted) return;
      setPage({ key, bars, failed });
      const last = bars.at(-1);
      const delay = last ? last.end + (last.end - last.start) - Date.now() + 3000 : 0;
      timer = window.setTimeout(load, Math.min(3600000, delay > 0 ? Math.max(delay, 3000) : 60000));
    }
    function resume() {
      if (document.hidden) {
        window.clearTimeout(timer);
        return;
      }
      setAttempt((x) => x + 1);
    }
    document.addEventListener("visibilitychange", resume);
    if (!document.hidden) void load();
    return () => {
      document.removeEventListener("visibilitychange", resume);
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [id, revision, calendar, timeframe, first, key, attempt]);
  return {
    bars: page?.key === key ? page.bars : undefined,
    failed: page?.key === key && page.failed,
    retry: () => setAttempt((n) => n + 1),
  };
}

// Display only. Approval resolves the authoritative ATR and portfolio exposure on the server.
function previewAtr(bars: PlanBar[], frame: string) {
  const rows = frame === "M1" ? bars.filter((b) => b.complete).slice(-16) : bars;
  if (rows.some((b) => b.session_conflict) || rows.length < 15 || rows.at(-1) !== bars.at(-1)) return;
  let atr = 0;
  for (let i = 1; i < rows.length; i++) {
    const prev = +rows[i - 1].close,
      bar = rows[i];
    const range = Math.max(+bar.high, prev) - Math.min(+bar.low, prev);
    atr = i <= 14 ? atr + range / 14 : (atr * 13 + range) / 14;
  }
  return atr > 0 && Number.isFinite(atr) ? atr : undefined;
}

export function entryPreview(p: Inputs, bars: PlanBar[]) {
  const { account, symbol, mode, side, points } = p;
  const snapshot = account.snapshot;
  const rule = snapshot.instruments?.find((r) => r.symbol === symbol);
  const tick = Number(rule?.tick_size);
  const digits = decimalPlaces(rule?.tick_size ?? "");
  const last = bars.at(-1);
  const capture = mode === "capture",
    trend = mode === "trend";
  const atr = capture || p.offset ? previewAtr(bars, p.timeframe) : undefined;
  const sign = side === "buy" ? 1 : -1;
  function shifted(base: number, dir: number, mult: number) {
    if (!atr || !(tick > 0 && base > 0 && mult > 0)) return NaN;
    const ticks = (base + dir * mult * atr) / tick;
    return (dir > 0 ? Math.ceil(ticks - 1e-8) : Math.floor(ticks + 1e-8)) * tick;
  }
  let entry = Number(p.target),
    stop = Number(p.sl);
  const take = capture ? 0 : Number(p.tp);
  if (capture) {
    const bar = last && side && (p.timeframe !== "M1" || last.complete) ? last : undefined;
    entry = shifted(Number(sign > 0 ? bar?.high : bar?.low), sign, 0.3);
    stop = shifted(Number(sign > 0 ? bar?.low : bar?.high), -sign, 0.3);
  } else if (trend) {
    entry = trendAt(bars, points, bars.length - 1) ?? NaN;
  } else if (mode === "sma20_v1") {
    entry = bars.length >= 20 ? bars.slice(-20).reduce((sum, b) => sum + Number(b.close), 0) / 20 : NaN;
  } else if (p.offset) {
    entry = shifted(entry, p.above ? 1 : -1, Number(p.multiplier));
  }
  const levels = { entry, stop, take, atr, digits, reference: last?.end };
  const quote = snapshot.quotes?.[symbol];
  const now = Date.now();
  const ready = p.online && fresh(quote, now);
  function size() {
    if (!side || !rule || !(entry > 0 && stop > 0 && tick > 0) || !ready) return;
    if (mode === "pending" && !p.offset && !priceOnGrid(p.target, tick)) return { error: "请核对目标价精度" };
    if (!capture && (!priceOnGrid(p.sl, tick) || (p.tp && !priceOnGrid(p.tp, tick))))
      return { error: "请核对止损止盈精度" };
    const gap = (entry - stop) * sign;
    const profit = (take - entry) * sign;
    if (gap <= 0) return { error: "初始止损需" + (sign > 0 ? "低于" : "高于") + "参考入场价" };
    if (take && profit <= 0) return { error: "止盈需" + (sign > 0 ? "高于" : "低于") + "参考入场价" };
    const valuation = dollarTick(rule, account.identity.currency, snapshot.usd_chf_quote, now);
    if ("error" in valuation) return { error: valuation.error };
    const distance = gap + (p.onClose ? Number(p.deviation) : 0);
    const cost = (distance / tick) * valuation.tickUsd;
    const step = Number(rule.lot_step),
      min = Number(rule.lot_min),
      max = Number(rule.lot_max);
    const limit = Math.min(
      +p.loss,
      +p.risk - Number(account.direct_entry?.current_risk_usd ?? 0),
      Number(p.groupLimit || p.risk),
    );
    if (!(min > 0 && step > 0 && max >= min && cost > 0 && +p.lots > 0 && +p.loss > 0 && +p.risk > 0)) return;
    const lots = p.budget ? Math.floor(Math.min(limit / cost, +p.lots, max) / step + 1e-9) * step : +p.lots;
    if (lots < min - 1e-9 || lots > max + 1e-9 || Math.abs(lots / step - Math.round(lots / step)) > 1e-6)
      return { error: p.budget ? "可用额度或手数上限不足最小手数" : "请核对手数范围和步长" };
    return {
      lots: lots.toFixed(decimalPlaces(rule.lot_step)),
      risk: (cost * lots).toFixed(2),
      gap: Number((gap / distanceSize(symbol)).toFixed(2)) + " " + distanceUnit(symbol),
      reward: take ? (profit / distance).toFixed(2) + "R" : undefined,
      error: cost * lots > limit + 1e-8 ? "预计风险超过可用额度" : undefined,
    };
  }
  return { ...levels, quote: ready ? quote : undefined, estimate: size() };
}
export type EntryPreview = ReturnType<typeof entryPreview>;
