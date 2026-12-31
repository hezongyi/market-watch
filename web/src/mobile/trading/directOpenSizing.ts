import { splitLots, validParts } from "./lotAllocation";
import type { DirectOpenState } from "./trading";

export type Side = "buy" | "sell";
type Rule = NonNullable<DirectOpenState["snapshot"]["instruments"]>[number];
type Quote = NonNullable<DirectOpenState["snapshot"]["quotes"]>[string];

const pipSizes: Record<string, number> = {
  EURUSD: 0.0001,
  USDCAD: 0.0001,
  XAUUSD: 0.01,
};
export const presets = [
  { stop: 10, reward: 2 },
  { stop: 20, reward: 2 },
  { stop: 30, reward: 2 },
  { stop: 20, reward: 3 },
];
export const defaultPreset = presets[1];

export function fresh(quote: Quote | null | undefined, now: number) {
  return (
    !!quote && now >= quote.observed_at && now - quote.observed_at <= 15_000
  );
}

export function decimalPlaces(value: string) {
  return (value.replace(/(\.\d*?)0+$/, "$1").split(".")[1] ?? "").length;
}

export function distanceUnit(symbol: string) {
  return symbol === "BTCUSD" ? "USD" : "pip";
}

export function distanceSize(symbol: string) {
  return pipSizes[symbol] ?? 1;
}

export function quoteParts(value: string, symbol: string, rule: Rule) {
  const places = Math.max(
    decimalPlaces(rule.tick_size ?? ""),
    decimalPlaces(value),
  );
  const [whole, fraction = ""] = Number(value).toFixed(places).split(".");
  const pipPlaces = pipSizes[symbol]
    ? Math.round(-Math.log10(pipSizes[symbol]))
    : places;
  const regular = fraction.slice(
    0,
    Math.max(0, Math.min(pipPlaces, places) - 2),
  );
  const emphasized = fraction.slice(regular.length, pipPlaces);
  return {
    prefix: whole + (fraction ? "." + regular : ""),
    emphasized,
    fraction: fraction.slice(pipPlaces),
  };
}

export function protectionPrices(
  rule: Rule,
  quote: Quote,
  side: Side,
  preset: typeof defaultPreset,
) {
  const step = Number(rule.tick_size);
  const places = decimalPlaces(rule.tick_size ?? "");
  const entry = Number(side === "buy" ? quote.ask : quote.bid);
  const stopTicks = Math.ceil(
    (preset.stop * distanceSize(rule.symbol)) / step - 1e-9,
  );
  const entryTicks = Math.round(entry / step);
  const direction = side === "buy" ? 1 : -1;
  return {
    sl: ((entryTicks - direction * stopTicks) * step).toFixed(places),
    tp: ((entryTicks + direction * stopTicks * preset.reward) * step).toFixed(
      places,
    ),
  };
}

export function priceOnGrid(value: string, tick: number) {
  if (!/^\d{1,18}(\.\d{1,10})?$/.test(value) || Number(value) <= 0)
    return false;
  const steps = Number(value) / tick;
  return Math.abs(steps - Math.round(steps)) < 1e-6;
}

export function dollarTick(rule: Rule, currency: string, fxQuote: DirectOpenState["snapshot"]["usd_chf_quote"], now: number) {
  const { symbol } = rule;
  const tick = Number(rule.tick_size);
  let tickUsd = Number(rule.tick_value);
  if (symbol === "BTCUSD") tickUsd = tick * Number(rule.usd_contract_size);
  else if (currency === "CHF") {
    const fx = fxQuote;
    if (!fx || !fresh(fx, now)) return { error: "等待最新 USD/CHF 汇率" };
    tickUsd /= Number(fx.bid);
  }
  if (!(tickUsd > 0) || !Number.isFinite(tickUsd)) return { error: "暂无法计算品种的美元风险" };

  return { tickUsd };
}

export function sizeOrder({
  state,
  currency,
  symbol,
  side,
  sl,
  tp,
  risk,
  parts,
  now,
}: {
  state: DirectOpenState;
  currency: string;
  symbol: string;
  side: Side;
  sl: string;
  tp: string;
  risk: string;
  parts?: string;
  now: number;
}) {
  const rule = state.snapshot.instruments?.find(
    (instrument) => instrument.symbol === symbol,
  );
  const quote = state.snapshot.quotes?.[symbol];
  const limit = state.limits[symbol];
  if (!rule?.trade_allowed || !quote || !limit)
    return { error: "当前品种的合约或报价不可用" };
  const tick = Number(rule.tick_size);
  const lotStep = Number(rule.lot_step);
  const lotMax = Number(rule.lot_max);
  if (!(tick > 0 && lotStep > 0 && lotMax > 0))
    return { error: "券商合约规则不完整" };

  if (!sl) return { error: "请填写止损价" };
  if (!priceOnGrid(sl, tick)) return { error: "止损价不符合券商价格步进" };
  if (tp && !priceOnGrid(tp, tick))
    return { error: "止盈价不符合券商价格步进" };
  if (!/^\d{1,18}(\.\d{1,10})?$/.test(risk) || Number(risk) <= 0)
    return { error: "请输入大于 0 的允许亏损金额" };

  const direction = side === "buy" ? 1 : -1;
  const entry = Number(side === "buy" ? quote.ask : quote.bid);
  const stopDistance = direction * (entry - Number(sl));
  const targetDistance = tp ? direction * (Number(tp) - entry) : 0;
  const minDistance = Math.max(
    Number(rule.stop_distance),
    Number(rule.freeze_distance),
  );
  if (stopDistance <= 0 || stopDistance + tick * 1e-7 < minDistance)
    return { error: "止损价方向不正确或距离太近" };
  if (tp && (targetDistance <= 0 || targetDistance + tick * 1e-7 < minDistance))
    return { error: "止盈价方向不正确或距离太近" };

  const valuation = dollarTick(rule, currency, state.snapshot.usd_chf_quote, now);
  if (valuation.tickUsd == null) return { error: valuation.error };
  const tickUsd = valuation.tickUsd;
  const unitRisk = ((stopDistance + Number(limit.deviation)) / tick) * tickUsd;
  const used = state.direct_entry.current_risk_usd;
  const available = used == null ? Number(risk) : Math.min(Number(risk), Number(state.direct_entry.account_risk_usd) - Number(used));
  const reference = state.snapshot.references?.[symbol];
  const basis = reference && fresh(reference, now) ? Number(side === "buy" ? reference.ask : reference.bid) : undefined;
  const steps = Math.floor(
    Math.min(available / unitRisk, lotMax) / lotStep + 1e-9,
  );
  const requested = parts ?? "1";
  if (!validParts(requested)) return { error: "下单份数须为 1 至 10" };
  const fees = state.direct_entry.fees?.[symbol];
  const floor = Number(fees?.minimum ?? 0);
  const rate = Number(fees?.per_lot ?? 0);
  const fx = state.snapshot.usd_chf_quote;
  if ((floor || rate) && currency === "CHF" && (!fx || !fresh(fx, now) || !(Number(fx.bid) > 0)))
    return { error: "等待最新 USD/CHF 汇率" };
  const feeFx = currency === "CHF" && fx ? 1 / Number(fx.bid) : 1;
  const precision = decimalPlaces(rule.lot_step);
  const quantities = (n: number) => splitLots((n * lotStep).toFixed(precision), requested, rule);
  const charges = (n: number) => quantities(n).reduce(
    (sum, qty) => sum + Math.max(floor, rate * Number(qty)) * feeFx, 0,
  );
  let best = steps;
  if (floor || rate) {
    if (!Number.isSafeInteger(steps)) return { error: "请核对手数步长与风险限额" };
    let lo = Math.ceil(Number(rule.lot_min) / lotStep - 1e-9), hi = steps;
    best = 0;
    while (lo <= hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (mid * lotStep * unitRisk + charges(mid) <= available + 1e-10) {
        best = mid;
        lo = mid + 1;
      } else hi = mid - 1;
    }
  }
  const lots = best * lotStep;
  const commission = floor || rate ? charges(best) : 0;
  const slots = state.direct_entry.remaining_slots;
  if (slots != null && quantities(best).length > slots)
    return { error: "账户订单或持仓容量不足，请核对份数" };
  if (lots + lotStep * 1e-7 < Number(rule.lot_min))
    return { error: "允许亏损不足以覆盖最小手数" };
  return {
    estimate: {
      lots: lots.toFixed(decimalPlaces(rule.lot_step)),
      risk: lots * unitRisk + commission,
      commission,
      stop: basis == null ? undefined : direction * (basis - Number(sl)) / distanceSize(symbol),
      target: tp && basis != null ? direction * (Number(tp) - basis) / distanceSize(symbol) : undefined,
      profit: tp ? (targetDistance / tick) * tickUsd * lots - commission : undefined,
      rewardR: tp ? ((targetDistance / tick) * tickUsd * lots - commission) / (unitRisk * lots + commission) : undefined,
      marginBlocked:
        Number(rule.margin_per_lot) * lots > Number(state.snapshot.free_margin),
    },
  };
}

export function spreadInUnits(symbol: string, quote: Quote) {
  return (Number(quote.ask) - Number(quote.bid)) / distanceSize(symbol);
}
