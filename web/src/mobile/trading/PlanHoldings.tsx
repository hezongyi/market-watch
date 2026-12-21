import { ChevronRight, History, Plus } from "lucide-react";
import { singleEntryReceipt } from "./planPresentation";
import { displayDecimal, money } from "./format";
import { displayTime } from "../displayTime";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import type { Order, Plan } from "./trading";
import { ruleAction, ruleCondition, waitingRules } from "./PlanOverview";
import "./plan-holdings.css";

type Props={cached?:boolean;plan:Plan; currency:string; timeline?:boolean; disabled:boolean; orders:Order[];
  openPlan(id:string):void; openOrder(order:Order):void; transfer?(ticket?:string):void; history():void;
  openHoldings?():void; sourceNames?: Record<string, string>; expansion?: Map<string, boolean>; entryKey?: string};

export default function PlanHoldings({cached,plan,currency,timeline,disabled,orders,openOrder,openPlan,transfer,history,openHoldings,sourceNames,expansion,entryKey}:Props){
  const pnlSummary=summarizePnl(orders);
  const total=pnlSummary.missing?null:Number(pnlDecimal(pnlSummary.total));
  const quantity=orders.reduce((sum,o)=>sum+Number(o.lots),0);
  const qty=orders.length+" 笔 · "+displayDecimal(quantity.toFixed(10),2)+" 手";
  const pnl=<strong style={{color:total===null?undefined:total<0?"var(--down)":"var(--up)"}}>
    {total===null?"待核对":(total>0?"+":"")+money(total.toFixed(2))}</strong>;
  const entry=singleEntryReceipt(plan);
  const waiting = waitingRules(plan);
  const facts=orders.map(order=>{
    const source=plan.managed_positions?.find(p=>p.ticket===order.ticket)??order.position;
    const origin=source ? source.source_plan_id : entry?.ticket===order.ticket ? plan.id : undefined;
    const rules=plan.rules?.filter(r=>r.ticket===order.ticket)??[];
    const next = waiting.filter(rule => rule.ticket === order.ticket || rule.targets?.some(item => item.ticket === order.ticket));
    const rule = next.length === 1 ? next[0] : undefined;
    const latest=rule??rules.find(r=>r.quote);
    const places=latest?.price_places??0;
    const px=(v:string)=>displayDecimal(v,places);
    const direction=order.order_type==="buy"?1:-1;
    const diff=(Number(order.open_price)-Number(source?.initial_sl??latest?.initial_sl))*direction;
    const progress=Number(latest?.progress_r);
    const sl=Number(order.sl)>0?px(order.sl):"待核对";
    const basis=source && "risk_basis" in source?source.risk_basis:"entry";
    const tickets=source && "tickets" in source ? source.tickets??[] : [];
    const chain=[...new Set(tickets.map(t=>t.ticket).filter(Boolean))];
    const manager=plan.managed_positions?.find(p=>p.ticket===order.ticket);
    const started=manager?.manager_started_at??manager?.assignments?.find(a=>a.ended_at===null)?.started_at;
    const positionLabel = manager?.manager_plan_id && manager.manager_plan_id !== plan.id
      ? sourceNames?.[manager.manager_plan_id] ?? "其他计划" : plan.spec.title;
    return {order,origin,px,progress,direction,diff,sl,rule,latest,basis,chain,started,next,positionLabel,
      managerVersion:manager?.manager_version ?? plan.approved_version};
  });
  const groups = new Map<string | null | undefined, typeof facts>();
  for (const fact of facts) {
    const group = groups.get(fact.origin);
    if (group) group.push(fact);
    else groups.set(fact.origin, [fact]);
  }
  function sourceTitle(origin: string | null | undefined) {
    if (origin === plan.id) return plan.spec.title;
    if (origin) return sourceNames?.[origin] ?? "来源计划 · " + origin.slice(0, 8);
    return origin === null ? "外部持仓" : "来源待核对";
  }
  const metrics = <>
    <span><small>管理持仓</small><strong>{qty}</strong></span>
    <span><small>{cached?"快照止损":"有效止损"}</small><strong>{orders.length===1?facts[0].sl:"逐笔查看"}</strong></span>
    <span><small>净浮盈亏 · {currency}</small>{pnl}</span>
  </>;
  if(timeline) return openHoldings
    ? <button className="metrics plan-holdings-summary" onClick={openHoldings}>{metrics}<ChevronRight size={16}/></button>
    : <div className="metrics plan-holdings-summary">{metrics}</div>;
  return <section className="oms-holdings" aria-label="关联券商订单">
    <div className="holding-total">
      <small>持仓净浮盈亏 · {currency}</small><div>{pnl}<span>{qty}</span></div>
      <small>管理计划 · {plan.spec.title} v{plan.approved_version}</small>
    </div>
    <header><strong>按开仓来源</strong>{transfer&&(plan.spec.positions||plan.spec.external)&&<button disabled={disabled} onClick={()=>transfer()}><Plus size={16}/>加入持仓</button>}</header>
    {[...groups].map(([origin, positions]) => <section className="plan-source-group" key={origin ?? (origin === null ? "external" : "unknown")}>
      {groups.size > 1 && <h4 className="plan-source-heading">{sourceTitle(origin)} · {positions.length} 笔</h4>}
      {positions.map(({order,px,progress,direction,diff,sl,rule,latest,basis,chain,started,next,positionLabel,managerVersion})=>
      <article key={order.position?.position_id ?? order.ticket}>
        <details key={entryKey} open={expansion?.get(entryKey+":"+(order.position?.position_id ?? order.ticket)) ?? orders.length===1}
          onToggle={event => expansion?.set(entryKey+":"+(order.position?.position_id ?? order.ticket), event.currentTarget.open)}>
          <summary><span><b>{groups.size === 1 ? sourceTitle(origin) : order.symbol}</b>
            <small>#{order.ticket} · {direction===1?"买入":"卖出"} {displayDecimal(order.lots,2)} 手</small></span>
            {Number.isFinite(progress)&&<strong style={{color:progress>=0?"var(--up)":"var(--down)"}}>{progress>0?"+":""}{progress.toFixed(2)}R</strong>}
            <ChevronRight size={16}/></summary>
          <dl>
            <div><dt>入场 → {cached?"上次":"当前"}</dt><dd>{px(order.open_price)} → {latest?.quote?px(latest.quote):"等待报价"}</dd></div>
            <div><dt>{cached?"快照止损":"有效止损"}</dt><dd>{sl}{Number(order.sl)>0&&(Number(order.sl)-Number(order.open_price))*direction>=0?" · 已保本":""}</dd></div>
            <div><dt>{basis==="adoption"?"接管":basis==="specified"?"指定":"原始"} 1R</dt><dd>{diff>0?px(diff.toFixed(10)):"无可核实基准"}</dd></div>
            {!!chain.length && <div><dt>票号链路</dt><dd>{chain.map(ticket=>"#"+ticket).join(" → ")}</dd></div>}
            <div><dt>当前管理</dt><dd>{positionLabel} · v{managerVersion}{started?<small>生效 {displayTime(started,true)}</small>:null}</dd></div>
            {!!next.length && <div><dt>{cached?"上次记录":rule?"下一步":"待执行"}</dt><dd>{rule ? ruleCondition(rule) + " · " + ruleAction(rule, plan) : next.length + " 条规则"}</dd></div>}
          </dl>
        </details>
        <footer>
          <button onClick={()=>openOrder(order)}>查看订单</button>
          {origin&&origin!==plan.id&&<button onClick={()=>openPlan(origin)}>来源计划</button>}
          {transfer&&<button disabled={disabled} onClick={()=>transfer(order.ticket)}>转交管理</button>}
        </footer>
      </article>)}
    </section>)}
    <button className="holding-records" onClick={history}><History size={18}/>过程记录<ChevronRight size={16}/></button>
  </section>;
}
