import {
  clockTime,
  dayKey,
  formatTimestamp,
  offsetLabel,
} from "../time/chartTime";

// A single mobile presentation zone. Never used for series aggregation or API bounds.
export const DEFAULT_DISPLAY_ZONE = "Asia/Shanghai";
let zone = DEFAULT_DISPLAY_ZONE;
export const displayZone = () => zone;
export function setDisplayZone(value: string) {
  zone = value;
}
export const displayOffset = (at = Date.now()) => offsetLabel(at, zone);
export function displayTime(value: unknown, compact = false): string {
  const at =
    typeof value === "number"
      ? value
      : typeof value === "string"
        ? Date.parse(value)
        : NaN;
  if (!Number.isFinite(at)) return "—";
  if (!compact) return formatTimestamp(at, zone);
  const day = dayKey(at, zone),
    today = dayKey(Date.now(), zone);
  return `${day.slice(0, 4) === today.slice(0, 4) ? day.slice(5) : day} ${clockTime(at, zone, false)} ${offsetLabel(at, zone)}`;
}
export function displayLocalTime(value: number): string {
  const day = dayKey(value, zone), today = dayKey(Date.now(), zone);
  return `${day.slice(0, 4) === today.slice(0, 4) ? day.slice(5) : day} ${clockTime(value, zone, false)}`;
}
export function displayClock(at: number) {
  return `${clockTime(at, zone)} ${offsetLabel(at, zone)}`;
}
export function displayDay(at: number) {
  return `${dayKey(at, zone)} ${offsetLabel(at, zone)}`;
}
