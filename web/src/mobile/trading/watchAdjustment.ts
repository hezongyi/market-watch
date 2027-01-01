import type {Plan, Spec, Step} from "./trading";

export function existingGuard(plan:Plan, positionId:string) {
  const overlay=plan.watch_scope?.spec;
  const source=overlay && Object.values(overlay.positions??{}).includes(positionId) ? overlay : plan.approved_spec;
  return source?.steps.find(s=>s.intent.sl_policy==="entry_break_even_v1" &&
    (source.entry_policy || source.positions?.[s.intent.position_step??""]===positionId))?.condition?.threshold;
}

export function watchAdjustment(plan:Plan, guard:string, tp:string): Spec {
  const prior=plan.approved_spec;
  const review=plan.broker_review;
  if (!prior || !plan.watch_protection || !review?.complete || !review.orders.length)
    throw Error("等待完整券商快照");
  const holdings=review.orders.filter(o=>o.status==="position");
  if(!holdings.length || holdings.length!==plan.managed_positions?.length ||
     new Set(holdings.map(o=>o.ticket)).size!==holdings.length)
    throw Error("持仓范围已变化，请重新核对");
  if(review.orders.some(o=>o.status!=="position" && o.status!=="pending"))
    throw Error("等待券商核实全部票据");
  const positions:Record<string,string>={};
  const steps:Step[]=[];
  for(const [index, order] of holdings.entries()){
    const item=plan.managed_positions?.find(p=>p.ticket===order.ticket && p.manager_plan_id===plan.id &&
      p.manager_version===plan.approved_version);
    if(!item || !Number(order.sl)) throw Error("请重新核对持仓归属及有效止损");
    const alias="p"+index;
    positions[alias]=item.position_id;
    const source=prior.steps.find(s=>s.module==="entry" ||
      (s.intent.position_step && prior.positions?.[s.intent.position_step]===item.position_id));
    if(!source)throw Error("缺少原授权，无法核对交易限制");
    const {symbol,rule_version,max_loss_usd,max_spread,max_deviation}=source.intent;
    const base={symbol,rule_version,max_loss_usd,max_spread,max_deviation,position_step:alias,action:"modify" as const};
    const level=guard || existingGuard(plan,item.position_id);
    if(level)steps.push({id:"guard_"+alias,module:"protection",
      condition:{source:"mt4_exit_v1",kind:order.order_type==="buy"?"at_or_above":"at_or_below",threshold:level},
      intent:{...base,sl_policy:"entry_break_even_v1"}});
    if(tp)steps.push({id:"target_"+alias,module:"protection",condition:{kind:"immediate"},intent:{...base,tp}});
  }
  return {title:prior.title,idea:prior.idea,schema_version:2,management_end:"until_flat",expires_at:null,
    notify_ntfy:true,max_account_risk_usd:prior.max_account_risk_usd,positions,steps};
}
