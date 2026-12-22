import { ChevronRight, Route, ShieldCheck } from "lucide-react";
import { planPresentation } from "./planPresentation";
import { plansForTicket, type Order, type Plan } from "./trading";

export default function OrderManagement({order, plans, disabled, openPlan, edit, transfer}:{
  order:Order; plans:Plan[]; disabled:boolean; openPlan(id:string):void;
  edit(id:string):void; transfer():void;
}) {
  const pos=order.position;
  const pending=order.status==="pending";
  const source=pos?.source_plan_id;
  const manager=pos?.manager_plan_id;
  const host=plans.find(p=>p.id===manager);
  const linked=pos?[]:plansForTicket(plans,order.ticket);
  const title=(id:string)=>plans.find(p=>p.id===id)?.spec.title || "查看计划";
  const prior=pos?.tickets?.find(t=>t.ticket===order.ticket)?.previous_ticket;
  const previous=new Set(pos?.assignments?.filter(a=>a.ended_at && a.plan_id!==source && a.plan_id!==manager).map(a=>a.plan_id));
  function row(label:string, hint:string, id?:string|null, origin=false) {
    const Icon=origin?Route:ShieldCheck;
    const body=<>{(origin || id) && <Icon size={19}/>}<span>{label}{hint && <small>{hint}</small>}</span></>;
    return id?<button key={label+id} className="ticket-relation" onClick={()=>openPlan(id)}>{body}<ChevronRight size={16}/></button>:
      <div className="ticket-relation">{body}</div>;
  }
  const version=pos?.managed_version ?? host?.approved_version;
  const stopped=host?.state==="stopped";
  const canEdit=host && !stopped && host.version===host.approved_version && ["active","paused_entries"].includes(host.state);
  return <section aria-label="持仓归属">
    <h3>管理关系</h3>
    <div className="ticket-card">
      {row((pending?"挂单来源":"开仓来源")+" · "+(source?title(source):source===null?"外部订单":linked.length?"见关联计划":"待核对"),
        [prior && "原票 #"+prior,order.open_time||order.broker_time].filter(Boolean).join(" · "),source,true)}
      {manager ? row((stopped?"管理已停止":"当前管理")+" · "+title(manager),
        [version && "v"+version,stopped?"重新核对后恢复":host?.supervision?.next_action || host?.watch?.next || "查看计划规则"].filter(Boolean).join(" · "),manager) :
        !linked.length && row("未托管",pending?"成交后可以加入计划":"仅保留券商订单设置")}
      {Array.from(previous,id=>row("曾管理 · "+title(id),"",id))}
      {linked.map(plan=>{
        const conflict=Object.hasOwn(plan.broker_review?.protection_conflicts||{},order.ticket);
        const state=plan.watch?.protection_status;
        const protection=conflict?"券商保护待核对":state==="done"?"计划保护已确认":state==="sent"?"计划保护等待券商确认":state==="no_improvement"?"保留现有止损":"保护状态见计划详情";
        return row("关联计划 · "+plan.spec.title,"OMS 下一步 · "+(plan.supervision?.next_action || plan.watch?.next || planPresentation(plan).detail)+"\n计划保护 · "+protection,plan.id);
      })}
      {manager && !pending && <div className="ticket-manage-actions">
        {canEdit && <button disabled={disabled} onClick={()=>edit(manager)}>调整规则</button>}
        <button disabled={disabled} onClick={transfer}>转交管理</button>
      </div>}
    </div>
  </section>;
}
