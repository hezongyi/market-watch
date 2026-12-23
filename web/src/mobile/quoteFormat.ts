const currencies = new Set([
  "USD",
  "EUR",
  "JPY",
  "GBP",
  "CHF",
  "CAD",
  "AUD",
  "NZD",
  "CNH",
  "CNY",
  "HKD",
  "SGD",
  "NOK",
  "SEK",
  "DKK",
  "ZAR",
  "MXN",
  "TRY",
  "PLN",
]);
const formatters = new Map<string, Intl.NumberFormat>();
/** Display rounding only; chart observations and cached prices retain precision. */
export function formatWatchPrice(
  price: unknown,
  precision?: unknown,
  symbol = "",
) {
  if (typeof price !== "number" || !Number.isFinite(price)) return "—";
  const valid =
    typeof precision === "number" &&
    Number.isInteger(precision) &&
    precision >= 0 &&
    precision <= 12;
  const pair = symbol.toUpperCase().replace(/\/|=X/g, "");
  const forex =
    pair.length === 6 &&
    currencies.has(pair.slice(0, 3)) &&
    currencies.has(pair.slice(3));
  const digits = forex ? (pair.endsWith("JPY") ? 3 : 5) : valid ? precision : 8;
  const minimum = forex || valid ? digits : 0;
  const key = `${minimum}:${digits}`;
  let formatter = formatters.get(key);
  if (!formatter) {
    formatter = new Intl.NumberFormat("en-US", {
      minimumFractionDigits: minimum,
      maximumFractionDigits: digits,
    });
    formatters.set(key, formatter);
  }
  return formatter.format(price);
}

/** Fractional pip stays small; the preceding two digits are the quick-scan focus. */
export function watchPriceParts(formatted: string) {
  const fraction = formatted.split(".")[1];
  if (!fraction || fraction.length < 3)
    return { prefix: formatted, focus: "", tail: "" };
  return {
    prefix: formatted.slice(0, -3),
    focus: formatted.slice(-3, -1),
    tail: formatted.slice(-1),
  };
}

export function supportsPips(symbol: string) {
  const pair = symbol.toUpperCase().replace(/\/|=X/g, "");
  return (
    pair.length === 6 &&
    (currencies.has(pair.slice(0, 3)) ||
      ["XAU", "XAG"].includes(pair.slice(0, 3))) &&
    currencies.has(pair.slice(3))
  );
}
