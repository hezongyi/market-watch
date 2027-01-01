import { decimalUnits, fixedUnits } from "../decimalMath";
import type { WatchOrder } from "./trading";

const units = (x?:string) => decimalUnits(x ?? "",10) ?? 0n;
const lots = (n:bigint) => fixedUnits(n,10).replace(/(\.\d\d)0+$/, "$1").replace(/(\.\d\d\d*?[1-9])0+$/, "$1");

export function watchTotals(rows:WatchOrder[], digits:number) {
  if (!rows.length || rows.some(o=>!units(o.lots)||!units(o.open_price)||
    o.status!==rows[0].status||o.symbol!==rows[0].symbol||o.order_type.split("_")[0]!==rows[0].order_type.split("_")[0]) ||
    new Set(rows.map(o=>o.ticket)).size!==rows.length) return;
  const total=rows.reduce((n,o)=>n+units(o.lots),0n);
  function average(field:"open_price"|"sl"|"tp") {
    const covered=rows.filter(o=>units(o[field])>0n);
    const weight=covered.reduce((n,o)=>n+units(o.lots),0n);
    const sum=covered.reduce((n,o)=>n+units(o.lots)*units(o[field]),0n);
    const divisor=weight*10n**BigInt(10-digits);
    const value=weight ? fixedUnits((sum+divisor/2n)/divisor,digits) : "—";
    return {value,covered:lots(weight),missing:lots(total-weight),count:covered.length};
  }
  return {lots:lots(total),entry:average("open_price"),sl:average("sl"),tp:average("tp")};
}
