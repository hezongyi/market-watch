import { watchPriceParts } from "./quoteFormat";
import FitText from "./FitText";
import { rulePrice } from "./alertDistance";
import type { AlertConfig } from "../advanced/chartAlerts";
import { relations } from "../advanced/chartAlerts";

export function RulePrice({
  value,
  precision,
  threshold = false,
  fit = false,
}: {
  value: unknown;
  precision: unknown;
  threshold?: boolean;
  fit?: boolean;
}) {
  const text = rulePrice(value, precision),
    parts = watchPriceParts(text);
  const exact =
    threshold &&
    Number.isFinite(Number(value)) &&
    Number(text.replaceAll(",", "")) !== Number(value);
  const digits = (
    <>
      {parts.prefix}
      <b>{parts.focus}</b>
      {parts.tail && <sup>{parts.tail}</sup>}
    </>
  );
  return (
    <span
      data-fit={fit || undefined}
      className="alert-price-number"
      title={String(value ?? "")}
      aria-label={text}
    >
      {fit ? <FitText text={text}>{digits}</FitText> : digits}
      {exact && (
        <small className="alert-price-exact" aria-label={`完整阈值 ${value}`}>
          精确值 {String(value)}
        </small>
      )}
    </span>
  );
}
export function RuleCondition({
  config,
  precision,
  fallback,
}: {
  config: AlertConfig;
  precision: unknown;
  fallback: string;
}) {
  const c = config.condition;
  if (c.left.kind !== "price" || c.offset) return <strong>{fallback}</strong>;
  if (c.right?.kind === "constant")
    return (
      <span className="alert-threshold">
        <span>{relations[c.relation] || c.relation}</span>
        <RulePrice value={c.right.value} precision={precision} threshold fit />
      </span>
    );
  if (c.lower != null && c.upper != null)
    return (
      <span className="alert-threshold">
        <span>{relations[c.relation] || c.relation}</span>
        <span className="alert-price-range">
          <RulePrice value={c.lower} precision={precision} threshold fit />
          <span>–</span>
          <RulePrice value={c.upper} precision={precision} threshold fit />
        </span>
      </span>
    );
  return <strong>{fallback}</strong>;
}
