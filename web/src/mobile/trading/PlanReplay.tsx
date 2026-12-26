import {historyLabel} from "./planStatus";
import { ChevronRight } from "lucide-react";
import { displayTime } from "../displayTime";
import { displayDecimal, money, price } from "./format";
import type { LinkedOrder, PlanHistory } from "./PlanHistoryPanel";

export type ReplayPosition = {
  position_id:string; source_plan_id:string|null; original_lots:string; entry:string; initial_sl?:string;
  risk_basis?:string; lots_basis?:string; tickets:{ticket:string;previous_ticket?:string;opened?:string}[];
  protections:{command_id:string;sl:string;confirmed_at:number}[];
  assignments:{plan_id:string;version:number;generation:number;started_at:number}[];
};

const amount=(net:string)=>(Number(net)>0?"+":"")+money(net);
function rowAmount(order:LinkedOrder){
  if(order.net_complete&&order.net!=null)return amount(order.net);
  return order.reported_profit==null?"净额待核对":"来源盈亏 "+money(order.reported_profit);
}

export default function PlanReplay({plan,currency,select,openPlan,scoped=false}:{
  scoped?:boolean;
  plan:PlanHistory;currency:string;select(order:LinkedOrder):void;openPlan(id:string):void;
}){
  const positions=plan.positions??[];
  const groups=new Map<string,LinkedOrder[]>();
  for(const o of plan.orders){
    const id=o.position_id??"";
    const list=groups.get(id)??[];
    list.push(o);groups.set(id,list);
  }
  function closes(orders:LinkedOrder[],p?:ReplayPosition){
    return orders.map(o=>{
      // Only a genuine ticket replacement is a chain link; same-ticket
      // partial closes must show one ticket once.
      const next=p?.tickets.find(t=>t.previous_ticket===o.ticket && t.ticket!==o.ticket);
      return <button type="button" className="plan-history-order" key={o.id} onClick={()=>select(o)}>
        <span><small>{o.ended||"时间待核对"} · 券商</small>
          <b>{o.symbol} · #{o.ticket}{next?" → #"+next.ticket:""}</b>
          <small>平仓 {o.lots?displayDecimal(o.lots,2)+" 手":""}{o.close_price?" · "+price(o.close_price):""}</small>
        </span>
        <strong>{rowAmount(o)}</strong><ChevronRight size={16}/>
      </button>;
    });
  }
  const complete=plan.net_complete&&plan.net!=null;
  return <section className="plan-replay" aria-label="按计划复盘">
    <div className="replay-summary"><small>{scoped?"筛选范围内 · ":""}已实现净盈亏 {currency}</small>
      <strong className="history-net" data-sign={complete?Math.sign(Number(plan.net)):0}>{plan.traded === false ? "无成交" : complete ? amount(plan.net!) : "净额待核对"}</strong>
      <small>{historyLabel(plan) || (positions.length?positions.length+" 笔持仓 · ":"")+plan.order_count+" 次退出"}
        {complete || plan.traded === false ? "" : " · 费用信息不完整"}</small>
    </div>
    {(positions.length > 0 || plan.orders.length > 0) && <h3>交易过程</h3>}
    {positions.map(p=>{
      const changes=[
        ...p.assignments.map((g,i)=>({at:g.started_at,key:"a"+g.generation,
          title:i&&g.plan_id!==p.assignments[i-1].plan_id?"转交管理":i?"管理版本更新":"开始管理",
          detail:(g.plan_id===plan.plan_id?"本计划":"关联计划")+" · v"+g.version,planId:g.plan_id})),
        ...p.protections.map(g=>({at:g.confirmed_at,key:g.command_id,title:Number(g.sl)===Number(p.entry)?"止损移至保本":"调整保护止损",
          detail:price(g.sl)+" · 券商已确认",planId:""}))
      ].sort((a,b)=>a.at-b.at);
      const opening=p.tickets.find(t=>!t.previous_ticket);
      return <article key={p.position_id}>
        <header><small>{opening?.opened?opening.opened+" · 券商":"开仓时间待核对"}</small>
          <b>{p.lots_basis==="adoption"?"接管":p.source_plan_id===plan.plan_id?"本计划开仓":"关联计划开仓"} · {displayDecimal(p.original_lots,2)} 手</b>
          <small>入场 {price(p.entry)}{p.initial_sl?" · "+(p.risk_basis==="specified"?"指定基准":p.risk_basis==="adoption"?"接管止损":"初始止损")+" "+price(p.initial_sl):""}</small></header>
        {changes.map(c=><div key={c.key}><small>{displayTime(c.at,true)}</small>
          {c.planId&&c.planId!==plan.plan_id?<button className="replay-link" onClick={()=>openPlan(c.planId)}>{c.title} · 查看计划</button>:<b>{c.title}</b>}
          <small>{c.detail}</small></div>)}
        {closes(groups.get(p.position_id)??[],p)}
      </article>;
    })}
    {Array.from(groups).filter(([id])=>!positions.some(p=>p.position_id===id)).map(([id,orders])=>
      <article key={id}>{closes(orders)}</article>)}
  </section>;
}
