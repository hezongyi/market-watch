import { price } from "./format";

const currencies = new Set(
  "USD EUR GBP JPY CHF CAD AUD NZD SEK NOK DKK SGD HKD CNH CNY MXN ZAR TRY PLN CZK HUF THB INR ILS RUB BRL".split(
    " ",
  ),
);
export function scaleUnit(symbol: string, tick?: string) {
  const pair = symbol.toUpperCase().split(/[._-]/)[0];
  const fx =
    pair.length === 6 &&
    currencies.has(pair.slice(0, 3)) &&
    currencies.has(pair.slice(3));
  const factor = fx ? (pair.endsWith("JPY") ? 100 : 10000) : 1;
  return {
    fx,
    factor,
    unit: fx ? "pip" : tick ? "价差（1 tick = " + price(tick) + "）" : "价差",
    display: (value: string) =>
      String(Number((Number(value) * factor).toFixed(10))),
  };
}
export type ScaleTarget = {
  price: string;
  sl?: string;
  atr?: string;
  end?: number;
  shape?: {
    body: string;
    upper: string;
    lower: string;
    span: string;
    rising: boolean;
  };
};
export function ScaleBasis({
  target,
  label,
}: {
  target?: ScaleTarget;
  label: string;
}) {
  if (!target) return null;
  const s = target.shape;
  return (
    <details>
      <summary>
        {label} · {price(target.price)}
        {target.sl && " · SL " + price(target.sl)}
      </summary>
      {target.end && (
        <small>
          参考柱收盘{" "}
          {new Date(target.end).toLocaleString("zh-CN", { hour12: false })}
        </small>
      )}
      {target.atr && <p>ATR14 {Number(Number(target.atr).toPrecision(6))}</p>}
      {s && (
        <p>
          {Number(s.body) === 0 ? "十字" : s.rising ? "阳线" : "阴线"} · 实体{" "}
          {price(s.body)} · 振幅 {price(s.span)}
          <br />
          上影 {price(s.upper)} · 下影 {price(s.lower)}
        </p>
      )}
    </details>
  );
}
