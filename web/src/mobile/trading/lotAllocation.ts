type LotRule = { lot_min: string; lot_step: string; lot_max?: string };

export const validParts = (value: string) => /^(?:[1-9]|10)$/.test(value);

// Illustrate the total already sized by the risk calculator. Approval uses the server allocation.
export function splitLots(
  total: string,
  requested: string,
  rule: LotRule,
): string[] {
  const values = [total, rule.lot_min, rule.lot_step, rule.lot_max ?? total];
  if (!validParts(requested) || !values.every((v) => /^\d+(?:\.\d+)?$/.test(v)))
    return [];
  const precision = Math.max(
    2,
    ...values.map((v) => v.split(".")[1]?.length ?? 0),
  );
  const [volume, min, step, max] = values.map((v) => {
    const [whole, fraction = ""] = v.split(".");
    return BigInt(whole + fraction.padEnd(precision, "0"));
  });
  if (!step || !min || volume < min || volume % step) return [];
  const units = volume / step,
    possible = units / ((min + step - 1n) / step);
  const count = possible < BigInt(requested) ? possible : BigInt(requested);
  if (!count || ((units + count - 1n) / count) * step > max) return [];
  return Array.from({ length: Number(count) }, (_, i) => {
    const size =
      (units / count + (BigInt(i) >= count - (units % count) ? 1n : 0n)) * step;
    const raw = size.toString().padStart(precision + 1, "0");
    return (
      raw.slice(0, -precision) +
      "." +
      raw.slice(-precision).replace(/0+$/, "").padEnd(2, "0")
    );
  });
}
