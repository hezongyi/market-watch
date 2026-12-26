import type { Projection } from "./indicators";
import { barTime, type Bar, type Page, type Meta } from "./model";

export function volumeLabel(page?: Page, meta?: Meta) {
  const kind = page?.volume_kind ?? meta?.volume_kind;
  const unit = page?.volume_unit ?? meta?.volume_unit;
  if (kind === "price_count" || unit === "quotes") return "报价次数";
  if (kind === "tick_count" || unit === "price_changes") return "价格变动次数";
  const label =
    kind === "base" ? "成交量" : kind === "quantity" ? "来源数量" : "来源量";
  const units: Record<string, string> = {
    source_base: "基础币",
    source_quantity: "来源单位",
  };
  return unit ? label + " · " + (units[unit] ?? unit) : label;
}
export function studyDigits(name: string, digits: number) {
  if (name === "RSI" || name === "STOCH") return 2;
  if (name === "MACD" || name === "ATR") return Math.min(10, digits + 1);
  return digits;
}
const labels: Record<string, string> = {
  upper: "上轨",
  middle: "中轨",
  lower: "下轨",
  macd: "DIF",
  signal: "DEA",
  histogram: "柱",
  k: "K",
  d: "D",
  high: "阻力",
  low: "支撑",
  high_left: "前高",
  low_left: "前低",
  up: "上行",
  down: "下行",
  range_high: "区间高",
  range_low: "区间低",
};
export function studyReadout(
  plot: Projection,
  bars: Bar[],
  bar: Bar | undefined,
  digits: number,
) {
  if (!bar) return "—";
  const { study, rows, meta, offsets } = plot;
  const fields = meta.series.filter(({ key }) => {
    switch (meta.render_profile) {
      case "paio_v1":
        return /^(ema|pv)_\d$/.test(key);
      case "supertrend_pine_v1":
        return key === "up" || key === "down";
      case "nr_breakout_v1":
        return key === "range_high" || key === "range_low";
      case "rolling_range_squeeze_v1":
        return key === "sma" || key === "pct_rank";
      default:
        return true;
    }
  });
  const index = bars.findIndex((b) => b.start === bar.start);
  const values = fields.flatMap(({ key, label }, i) => {
    if (meta.render_profile === "rolling_range_squeeze_v1")
      i = meta.series.findIndex((s) => s.key === key);
    const b = bars[index - (offsets["plot" + i] || 0)];
    const r = b && rows.find((r) => r.time === barTime(b));
    const value = r?.drawing ? r.drawing[key] : r?.values[i];
    if (value == null || !Number.isFinite(value)) return [];
    const text =
      key === "pct_rank"
        ? value.toFixed(2) + "%"
        : value.toFixed(studyDigits(study.name, digits));
    return [
      fields.length === 1
        ? text
        : (labels[key] || label || key.toUpperCase()) + " " + text,
    ];
  });
  return values.join("  ·  ") || "—";
}
