
import {
  decimalPlaces,
  distanceSize,
  distanceUnit,
  dollarTick,
  fresh,
  priceOnGrid,
} from "./directOpenSizing";
import { trendAt, type PlanBar } from "./PlanCandleChart";
import { selectableBar } from "./chartData";
export { useEntryBars } from "./planBars";
import type { Account, ExitLinePoint } from "./trading";

export type EntryMode = "pending" | "capture" | "trend" | "sma20_v1";
type Inputs = {
  account: Account;
  symbol: string;
  side: "buy" | "sell" | "";
  mode: EntryMode;
  timeframe: string;
  points: ExitLinePoint[];
  target: string;
  sl: string; overrideStop?:boolean;
  tp: string;
  offset: boolean; captureOffset?:boolean;
  atrPeriod?: number;
  authoritative?: {atr?:string; end?:number};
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

export function entryPreview(p: Inputs, bars: PlanBar[],now=Date.now()) {
  const { account, symbol, mode, side, points } = p;
  const snapshot = account.snapshot;
  const rule = snapshot.instruments?.find((r) => r.symbol === symbol);
  const tick = Number(rule?.tick_size);
  const digits = decimalPlaces(rule?.tick_size ?? "");
  const last = bars.at(-1);
  const capture = mode === "capture",
    trend = mode === "trend";
  const atrPeriod = p.offset || capture ? p.atrPeriod ?? 14 : 14;
  const atr = capture && p.captureOffset===false ? undefined : p.authoritative ?
    ((!capture && !trend) || p.authoritative.end===last?.end ? Number(p.authoritative.atr)||undefined : undefined) :
    (capture || p.offset) && atrPeriod===14 ? previewAtr(bars,p.timeframe) : undefined;
  const sign = side === "buy" ? 1 : -1;
  function shifted(base: number, dir: number, mult: number, atrValue=atr) {
    if (!atrValue || !(tick > 0 && base > 0 && mult > 0)) return NaN;
    const ticks = (base + dir * mult * atrValue) / tick;
    return (dir > 0 ? Math.ceil(ticks - 1e-8) : Math.floor(ticks + 1e-8)) * tick;
  }
  let entry = Number(p.target),
    stop = Number(p.sl);
  const take = capture ? 0 : Number(p.tp);
  let captureProblem: string | undefined;
  if (capture) {
    const observed = p.timeframe !== "M1" && last?.time_closed === true && (last.observed_minutes ?? 0) > 0;
    const bar = last && (last.complete === true || observed) && selectableBar(last) && side ? last : undefined;
    const base = sign > 0 ? bar?.high : bar?.low;
    if (!bar) captureProblem = "等待有效参考柱，仍可保存草稿";
    else if (!(tick > 0)) captureProblem = "等待合约规格";
    else if (p.captureOffset === false && !priceOnGrid(base!, tick))
      captureProblem = "参考价不符合合约精度";
    else if (p.captureOffset && (!Number.isInteger(atrPeriod) || atrPeriod < 2 || atrPeriod > 200 ||
      (p.timeframe === "M1" && atrPeriod !== 14) || !/^\d{1,18}(\.\d{1,10})?$/.test(p.multiplier) || !(+p.multiplier > 0)))
      captureProblem = "请核对 ATR 周期和倍数";
    entry = captureProblem ? NaN : p.captureOffset===false ? Number(base) :
      shifted(Number(base), sign, p.captureOffset ? Number(p.multiplier) : 0.3);
    if(!p.overrideStop)stop = shifted(Number(sign > 0 ? bar?.low : bar?.high), -sign, 0.3,previewAtr(bars,p.timeframe)??NaN);
  } else if (trend) {
    const line = trendAt(bars, points, bars.length - (p.onClose ? 1 : 0)) ?? NaN;
    const direction = p.above ? 1 : -1;
    const ticks = line / tick;
    entry = p.offset ? shifted(line, direction, Number(p.multiplier)) :
      (p.above ? Math.ceil(ticks - 1e-8) : Math.floor(ticks + 1e-8)) * tick;
  } else if (mode === "sma20_v1") {
    entry = bars.length >= 20 ? bars.slice(-20).reduce((sum, b) => sum + Number(b.close), 0) / 20 : NaN;
  } else if (p.offset) {
    entry = shifted(entry, p.above ? 1 : -1, Number(p.multiplier));
  }
  const levels = { atrSource: atr ? (p.authoritative ? "服务端 ATR" : "本地估算 ATR") : undefined, entry, stop, take, atr, atrPeriod, digits, captureProblem, reference: capture ? last?.end : p.authoritative?.end ?? last?.end };
  const quote = snapshot.quotes?.[symbol];
  const ready = p.online && fresh(quote, now);
  function size(): {lots?:string; risk?:string; gap?:string; reward?:string; error?:string; indicative?:boolean; stamp?:number} | undefined {
    if (!side || !(entry > 0 && stop > 0)) return;
    const gap = (entry - stop) * sign;
    const profit = (take - entry) * sign;
    const slip = p.onClose ? Number(p.deviation) : 0;
    const distance = gap + slip;
    const geometry = {
      gap: gap > 0 ? Number((gap / distanceSize(symbol)).toFixed(2)) + " " + distanceUnit(symbol) : undefined,
      reward: take && profit > slip && gap > 0 ? ((profit - slip) / distance).toFixed(2) + "R" : undefined,
    };
    if (!rule || !(tick > 0)) return { ...geometry, error: "等待合约规格" };
    if (mode === "pending" && !p.offset && !priceOnGrid(p.target, tick)) return { error: "请核对目标价精度" };
    if (((!capture || p.overrideStop) && !priceOnGrid(p.sl, tick)) || (!capture && p.tp && !priceOnGrid(p.tp, tick)))
      return { error: "请核对止损止盈精度" };
    if (gap <= 0) return { error: "初始止损需" + (sign > 0 ? "低于" : "高于") + "参考入场价" };
    if (take && profit <= 0) return { error: "止盈需" + (sign > 0 ? "高于" : "低于") + "参考入场价" };
    const fx = snapshot.usd_chf_quote;
    const useFx = account.identity.currency === "CHF" && symbol !== "BTCUSD";
    const referenceFx = useFx && fx && fx.observed_at > 0 && fx.observed_at <= now && +fx.ask >= +fx.bid && +fx.bid > 0 ? fx : undefined;
    const valuation = dollarTick(rule, account.identity.currency, referenceFx, referenceFx?.observed_at ?? now);
    if ("error" in valuation) return { ...geometry, error: valuation.error };
    const cost = (distance / tick) * valuation.tickUsd;
    const step = Number(rule.lot_step),
      min = Number(rule.lot_min),
      max = Number(rule.lot_max);
    const exposure = account.direct_entry?.current_risk_usd;
    const known = ready && exposure != null && Number.isFinite(+exposure) && +exposure >= 0 &&
      account.observed_at != null && now >= account.observed_at && now - account.observed_at <= 15000;
    const limit = Math.min(
      +p.loss,
      known ? +p.risk - Number(exposure) : +p.risk,
      Number(p.groupLimit || p.risk),
    );
    if (!(min > 0 && step > 0 && max >= min && cost > 0 && +p.lots > 0 && +p.loss > 0 && +p.risk > 0)) return geometry;
    const lots = p.budget ? Math.floor(Math.min(limit / cost, +p.lots, max) / step + 1e-9) * step : +p.lots;
    if (lots < min - 1e-9 || lots > max + 1e-9 || Math.abs(lots / step - Math.round(lots / step)) > 1e-6)
      return { ...geometry, error: p.budget ? "可用额度或手数上限不足最小手数" : "请核对手数范围和步长" };
    return {
      lots: lots.toFixed(decimalPlaces(rule.lot_step)),
      risk: (cost * lots).toFixed(2),
      ...geometry,
      indicative: !known || (useFx && !fresh(fx, now)),
      stamp: useFx && !fresh(fx, now) ? referenceFx?.observed_at : quote?.observed_at,
      error: cost * lots > limit + 1e-8 ? "预计风险超过可用额度" : undefined,
    };
  }
  return { ...levels, quote: ready ? quote : undefined, estimate: size() };
}
export type EntryPreview = ReturnType<typeof entryPreview>;
