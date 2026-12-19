import { ChevronRight, History, Plus } from "lucide-react";
import { singleEntryReceipt } from "./planPresentation";
import { displayDecimal, money } from "./format";
import { displayTime } from "../displayTime";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import type { Order, Plan } from "./trading";
import "./plan-holdings.css";

type Props={cached?:boolean;plan:Plan; currency:string; timeline?:boolean; disabled:boolean; orders:Order[];
  openPlan(id:string):void; openOrder(order:Order):void; transfer?(ticket?:string):void; history():void};

export default function PlanHoldings({cached,plan,currency,timeline,disabled,orders,openOrder,openPlan,transfer,history}:Props){
  const pnlSummary=summarizePnl(orders);
  const total=pnlSummary.missing?null:Number(pnlDecimal(pnlSummary.total));
  const quantity=orders.reduce((sum,o)=>sum+Number(o.lots),0);
  const qty=orders.length+" 笔 · "+displayDecimal(quantity.toFixed(10),2)+" 手";
  const pnl=<strong style={{color:total===null?undefined:total<0?"var(--down)":"var(--up)"}}>
    {total===null?"待核对":(total>0?"+":"")+money(total.toFixed(2))}</strong>;
  const entry=singleEntryReceipt(plan);
  const facts=orders.map(order=>{
    const source=plan.managed_positions?.find(p=>p.ticket===order.ticket)??order.position;
    const origin=source ? source.source_plan_id : entry?.ticket===order.ticket ? plan.id : undefined;
    const rules=plan.rules?.filter(r=>r.ticket===order.ticket)??[];
    const rule=rules.find(r=>r.state==="waiting")??rules.find(r=>r.state==="stale");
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
    const manager=tickets.length ? plan.managed_positions?.find(p=>p.ticket===order.ticket) : undefined;
    const started=manager?.manager_started_at??manager?.assignments?.find(a=>a.ended_at===null)?.started_at;
    return {order,origin,px,progress,direction,diff,sl,rule,latest,basis,chain,started};
  });
  if(timeline)return <div className="oms-metrics">
    <span>管理持仓<b>{qty}</b></span><span>{cached?"快照止损":"有效止损"}<b>{orders.length===1?facts[0].sl:"逐笔查看"}</b></span>
    <span>浮盈亏 · {currency}{pnl}</span>
  </div>;
  return <section className="oms-holdings" aria-label="关联券商订单">
    <div className="holding-total">
      <small>持仓净浮盈亏 · {currency}</small><div>{pnl}<span>{qty}</span></div>
      <small>管理计划 · {plan.spec.title} v{plan.approved_version}</small>
    </div>
    <header><strong>按开仓来源</strong>{transfer&&(plan.spec.positions||plan.spec.external)&&<button disabled={disabled} onClick={()=>transfer()}><Plus size={16}/>加入持仓</button>}</header>
    {facts.sort((a,b)=>(a.origin??"").localeCompare(b.origin??"")).map(({order,origin,px,progress,direction,diff,sl,rule,latest,basis,chain,started})=>
      <article key={order.ticket}>
        <details open={orders.length===1}>
          <summary><span><b>{origin===plan.id?plan.spec.title:order.symbol+" · "+(origin?"其他计划开仓":origin===null?"外部持仓":"来源待核对")}</b>
            <small>#{order.ticket} · {direction===1?"买入":"卖出"} {displayDecimal(order.lots,2)} 手</small></span>
            {Number.isFinite(progress)&&<strong style={{color:progress>=0?"var(--up)":"var(--down)"}}>{progress>0?"+":""}{progress.toFixed(2)}R</strong>}
            <ChevronRight size={16}/></summary>
          <dl>
            <div><dt>入场 → {cached?"上次":"当前"}</dt><dd>{px(order.open_price)} → {latest?.quote?px(latest.quote):"等待报价"}</dd></div>
            <div><dt>{cached?"快照止损":"有效止损"}</dt><dd>{sl}{Number(order.sl)>0&&(Number(order.sl)-Number(order.open_price))*direction>=0?" · 已保本":""}</dd></div>
            <div><dt>{basis==="adoption"?"接管":basis==="specified"?"指定":"原始"} 1R</dt><dd>{diff>0?px(diff.toFixed(10)):"无可核实基准"}</dd></div>
            {!!chain.length && <div><dt>票号链路</dt><dd>{chain.map(ticket=>"#"+ticket).join(" → ")}</dd></div>}
            <div><dt>当前管理</dt><dd>{plan.spec.title} · v{plan.approved_version}{started?<small>生效 {displayTime(started,true)}</small>:null}</dd></div>
            {rule&&<div><dt>{cached?"上次记录":"下一步"}</dt><dd>{rule.side} {rule.comparison} {px(rule.level)} · {rule.close_lots?"平仓 "+displayDecimal(rule.close_lots,2)+" 手":rule.label}</dd></div>}
          </dl>
        </details>
        <footer>
          <button onClick={()=>openOrder(order)}>查看订单</button>
          {origin&&origin!==plan.id&&<button onClick={()=>openPlan(origin)}>来源计划</button>}
          {transfer&&<button disabled={disabled} onClick={()=>transfer(order.ticket)}>转交管理</button>}
        </footer>
      </article>)}
    <button className="holding-records" onClick={history}><History size={18}/>过程记录<ChevronRight size={16}/></button>
  </section>;
}
