/** Decimal boundaries stay integer based so display rounding never feeds calculations. */
export function decimalUnits(value: string, precision: number): bigint | undefined {
  if (!/^\d+(?:\.\d+)?$/.test(value) || value.length > 30) return;
  const [whole, fraction = ""] = value.split(".");
  if (fraction.length > precision) return;
  return BigInt(whole) * 10n ** BigInt(precision) +
    BigInt(fraction.padEnd(precision, "0") || "0");
}

export function fixedUnits(value: bigint, precision: number): string {
  const text = value.toString().padStart(precision + 1, "0");
  return precision
    ? `${text.slice(0, -precision)}.${text.slice(-precision)}`
    : text;
}
