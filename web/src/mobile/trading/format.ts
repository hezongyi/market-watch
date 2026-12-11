// Presentation only. Submitted intents and broker facts retain their decimal strings.
export function money(value?: string): string {
  const match = /^(-?)(\d+)(?:\.(\d+))?$/.exec(value ?? "");
  if (!match) return value == null ? "尚未同步" : "未知";
  const fraction = match[3] ?? "";
  let cents = BigInt(match[2]) * 100n + BigInt((fraction + "00").slice(0, 2));
  if ((fraction[2] ?? "0") >= "5") cents += 1n;
  const whole = (cents / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${match[1] && cents !== 0n ? "−" : ""}${whole}.${(cents % 100n).toString().padStart(2, "0")}`;
}

export function price(value?: string): string {
  if (value == null) return "尚未同步";
  // Remove padding beyond the broker's meaningful digits without rounding an
  // executable price or converting it to a binary floating-point number.
  return /^-?\d+(\.\d+)?$/.test(value) ? value.replace(/(\.\d*?)0+$/, "$1").replace(/\.$/, "") : "未知";
}

// Pad to the broker's precision while preserving any finer digits in the stored fact.
export function decimalPlaces(value?: string): number {
  return price(value).split(".")[1]?.length ?? 0;
}

export function displayDecimal(value: string, places: number): string {
  const [whole, fraction = ""] = price(value).split(".");
  const digits = fraction.padEnd(places, "0");
  return digits ? `${whole}.${digits}` : whole;
}
