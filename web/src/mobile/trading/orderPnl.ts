import { decimalUnits, fixedUnits } from "../decimalMath";
import type { WatchOrder as Order } from "./trading";

export function pnlUnits(value?: string) {
  if (value == null) return;
  const negative = value.startsWith("-");
  const units = decimalUnits(negative ? value.slice(1) : value, 10);
  return units == null ? undefined : negative ? -units : units;
}
export function pnlDecimal(value: bigint) {
  return (value < 0n ? "-" : "") + fixedUnits(value < 0n ? -value : value, 10);
}
export function netProfit(order: Order) {
  const values = [order.profit, order.commission, order.swap].map(pnlUnits);
  if (values.some(value => value == null)) return;
  return pnlDecimal(values.reduce<bigint>((sum, value) => sum + value!, 0n));
}
export function summarizePnl(orders: Order[]) {
  const groups = new Map<string, {symbol: string; value: bigint; positions: number; pending: number; missing: number}>();
  let gain = 0n, loss = 0n, missing = 0, positions = 0;
  for (const order of orders) {
    if (!["position", "pending"].includes(order.status)) continue;
    const group = groups.get(order.symbol) ?? {symbol: order.symbol, value: 0n, positions: 0, pending: 0, missing: 0};
    groups.set(order.symbol, group);
    if (order.status === "pending") {group.pending++; continue;}
    group.positions++; positions++;
    const value = pnlUnits(netProfit(order));
    if (value == null) {group.missing++; missing++; continue;}
    group.value += value;
    if (value > 0n) gain += value; else loss += value;
  }
  return {groups: [...groups.values()], gain, loss, total: gain + loss, missing, positions};
}
