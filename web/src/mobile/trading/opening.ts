export const pendingSide:Record<string,string> = {
  buy_stop:"Buy Stop", sell_stop:"Sell Stop", buy_limit:"Buy Limit", sell_limit:"Sell Limit",
};
export type OpeningChoice = {
  dispatch_until?:number;
  clock?:"first_recovery_v1";
  strategy:"original_only"|"chase"|"improve"|"retest";
  overflow?:"skip"|"retest";
  distance?:string; maximum?:string; unit?:"R"|"ATR"|"pip";
  period?:number; timeframe?:"H1"|"H4"|"D1"; min_rr?:string;
};
export type OpeningReference = {at:number; source:"mt4"|"close"; close?:string; bid?:string; ask?:string};
export type OpeningContext = {clock?:"first_recovery_v1"; retest_available?:boolean; status:string; start?:number; reason?:string; market?:boolean; pip?:string; reference?:OpeningReference};
export type OpeningPolicy = {
  dynamic_stop?:boolean; risk_reference?:{sl:string;start?:number;end?:number}; risk?:string; a?:string; b?:string;
  choice:OpeningChoice; limit:string; boundary?:string; retest?:string;
  clock?:"first_recovery_v1"; expected?:number; deadline?:number; start?:number; until?:number; window?:number; reference:OpeningReference;
  order_type:string; symbol:string; unit:string; tick:string;
};
export type OpeningEstimate = {sl?:string;historical?:boolean;reference_end?:number;unavailable?:string;branch:string; price:string; lots?:string; worst_risk?:string; fee_usd?:string; rr?:string};
export function openingSummary(p:OpeningPolicy){
  const {strategy,distance,maximum,unit}=p.choice;
  const type=p.order_type.startsWith("buy")?"Buy Limit":"Sell Limit";
  const parts = strategy==="original_only"?["仅按原价，触价未挂出则放弃"]:
    strategy==="retest"?["等待回踩"]:
    [`${strategy==="chase"?"允许追入":"允许改善成交"} ${distance} ${unit} · 边界 ${p.limit}`];
  if(p.retest)parts.push(`回踩挂 ${type} ${p.retest}，越价超过 ${maximum} ${unit}（${p.boundary}）放弃或撤单`);
  else if(distance)parts.push("超出范围放弃");
  if(p.clock)parts.push("首次恢复交易起最多 5 分钟");
  return parts.join(" · ");
}
