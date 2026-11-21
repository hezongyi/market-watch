import type { AlertConfig } from "../advanced/chartAlerts";

export function rulePrice(value: unknown, precision: unknown): string {
  const number =
    typeof value === "string" && value.trim()
      ? Number(value)
      : typeof value === "number"
        ? value
        : NaN;
  if (!Number.isFinite(number)) return "—";
  if (
    typeof precision !== "number" ||
    !Number.isInteger(precision) ||
    precision < 0 ||
    precision > 12
  )
    return String(value);
  return (
    Math.abs(number) < 0.5 * 10 ** -precision ? 0 : number
  ).toLocaleString("en-US", {
    minimumFractionDigits: precision,
    maximumFractionDigits: precision,
  });
}

// Decimal comparison/difference: crossing sides must not depend on float rounding.
function decimal(value: string | number) {
  const match = /^([+-]?)(\d+)(?:\.(\d*))?(?:e([+-]?\d+))?$/i.exec(
    String(value),
  );
  if (!match) return null;
  const scale = (match[3]?.length || 0) - Number(match[4] || 0);
  if (Math.abs(scale) > 30) return null;
  return {
    units: BigInt((match[1] === "-" ? "-" : "") + match[2] + (match[3] || "")),
    scale,
  };
}
export function priceDelta(a: string | number, b: string | number) {
  const left = decimal(a),
    right = decimal(b);
  if (!left || !right) return null;
  const scale = Math.max(0, left.scale, right.scale);
  const delta =
    left.units * 10n ** BigInt(scale - left.scale) -
    right.units * 10n ** BigInt(scale - right.scale);
  return {
    side: delta > 0n ? 1 : delta < 0n ? -1 : 0,
    difference: Number(delta < 0n ? -delta : delta) / 10 ** scale,
  };
}
export function fixedPrice(config: AlertConfig) {
  const c = config.condition;
  return (
    c.left.kind === "price" &&
    !c.offset &&
    (c.right?.kind === "constant" ||
      ["enter", "exit", "break_upper", "break_lower"].includes(c.relation))
  );
}
export function alertDistance(
  config: AlertConfig,
  price: string | number,
  precision: number,
) {
  if (!fixedPrice(config)) return "";
  const c = config.condition;
  const gap = (value: number) =>
    value > 0 && Number(value.toFixed(precision)) === 0
      ? "<" + rulePrice(10 ** -precision, precision)
      : rulePrice(value, precision);
  if (c.right?.kind === "constant" && c.right.value != null) {
    const delta = priceDelta(price, c.right.value);
    return !delta
      ? ""
      : delta.side === 0
        ? "位于目标价"
        : `${delta.side > 0 ? "高于" : "低于"}目标 ${gap(delta.difference)}`;
  }
  const lower = c.lower != null ? priceDelta(price, c.lower) : null,
    upper = c.upper != null ? priceDelta(price, c.upper) : null;
  if (!lower || !upper) return "";
  if (lower.side < 0) return `区间外 · 低于下沿 ${gap(lower.difference)}`;
  if (upper.side > 0) return `区间外 · 高于上沿 ${gap(upper.difference)}`;
  const top =
    c.relation === "break_upper" ||
    (c.relation !== "break_lower" && upper.difference <= lower.difference);
  return `区间内 · 距${top ? "上" : "下"}沿 ${gap(top ? upper.difference : lower.difference)}`;
}
