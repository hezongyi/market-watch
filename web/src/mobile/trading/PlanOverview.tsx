import { ruleValues } from "./PlanAdjustment";
import { stopSummary } from "./StopFields";
import {ruleLabels} from "./planStatus";
import { useState, type CSSProperties } from "react";
import { CircleCheck, Clock3, BookOpen, ChevronRight, History, LogIn, LogOut, Layers, ShieldCheck } from "lucide-react";
import { Button } from "../components/ui/button";
import { createPortal } from "react-dom";
import { managedAction, scaleStatus, planPresentation } from "./planPresentation";
import { scaleReason } from "./ScalePolicyEditor";
import { ScaleSummary } from "./ScaleSummary";
import MobileSelect from "../MobileSelect";
import { displayTime } from "../displayTime";
import { decimalPlaces, displayDecimal, money, price } from "./format";
import { phases, type Plan, type RuleFact } from "./trading";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import { triggerNames } from "./PositionRules";
import type { PlanPage } from "./planRoute";
import "./plan-overview.css";

export const modules = [
  ["entry","入场",LogIn],["protection","保护",ShieldCheck],["add","加仓",Layers],["exit","平仓",LogOut],
] as const;
const labels:Record<string,string> = {...phases,...ruleLabels,
  queued:"执行中",accepted:"执行中",dispatched:"等待回执",executing:"等待回执",
  unknown:"待核对",stale:"等待有效报价"};
function originalGuardStatus(state: string) {
  const names: Record<string, string> = {
    waiting: "等待收盘", candidate: "等待收紧", sent: "等待券商确认",
    done: "已确认", no_improvement: "保留原止损", disabled: "已停用",
  };
  return names[state] ?? "待核对";
}

function status(rule:RuleFact) {
  if(rule.quantity_issue)return "手数待核对";
  if(rule.reason==="MANUAL_REDUCTION")return "手工减仓已停用";
  if(rule.reason==="ALREADY_PROTECTED")return rule.trigger_kind==="broker_tp"?"保留券商止盈":"保留原止损";
  if(rule.reason==="NO_POSITION_AT_TIME")return "到时无持仓";
  if(rule.reason==="TIME_R_NOT_MET")return "未满足退出条件";
  if(rule.reason==="REDUCTION_PRIORITY"||rule.reason==="CLOSE_PRIORITY"||rule.reason==="GROUP_EXIT_PRIORITY")return "已跳过";
  return labels[rule.state]??"待核对";
}
function describe(rule:RuleFact,plan:Plan) {
  const step=plan.approved_spec?.steps.find(s=>s.id===rule.step_id);
  if(!step)return rule.label;
  const i=step.intent;
  if(i.original_fraction?.includes("/"))return "平原仓 "+i.original_fraction;
  if(i.original_fraction)return (step.targets?.length?"逐笔":"")+"平原仓 "+Number(i.original_fraction)*100+"%";
  if(i.action==="open")return (i.sizing==="risk_budget_usd_v1"?"加仓上限 ":"加仓 ")+price(i.lots)+" 手";
  if(i.sl_policy==="entry_break_even_v1")return "移至保本";
  return rule.label;
}
export function targetR(rule:RuleFact,plan:Plan) {
  const c=plan.workflow?.next?.find(n=>n.step_id===rule.step_id)?.condition ?? plan.approved_spec?.steps.find(s=>s.id===rule.step_id)?.condition;
  return c?.source==="mt4_r_v1"&&c.kind==="at_or_above"?Number(c.threshold):0;
}
type Navigate = (page: PlanPage, query?: URLSearchParams) => void;
type Props = { watchHero?: React.ReactNode; cached?: boolean; onAdd?(): void; disabled: boolean; plan: Plan; currency: string; navigate: Navigate; rulesOnly?: boolean };

export function ruleQuery(rule: RuleFact) {
  const params = new URLSearchParams({ step: rule.step_id, module: rule.defensive ? "protection" : rule.module });
  if (rule.position_id) params.set("position", rule.position_id);
  else if (rule.ticket) params.set("ticket", rule.ticket);
  return params;
}

export function waitingRules(plan: Plan) {
  const pending = (plan.rules ?? []).filter(rule => rule.state === "waiting" || rule.state === "stale");
  const identified = pending.filter(rule => plan.broker_review?.next_steps.includes(rule.step_id));
  return identified.length ? identified : pending;
}

export function ruleCondition(rule: RuleFact) {
  const config = rule.exit_condition;
  if(config?.drawdown_r) return rule.drawdown?.peak_r
    ? "最高 "+displayDecimal(rule.drawdown.peak_r,2)+"R · 回落至 "+displayDecimal(rule.drawdown.exit_r??"",2)+"R"
    : rule.level+"R 启动 · 回撤 "+config.drawdown_r+"R";
  const boundary = config?.boundary;
  if (boundary) {
    const basis = {trend:"趋势线",price:boundary.price,sma9_v1:"SMA9"}[boundary.basis];
    const mode = {touch:"触及",cross:"穿越",close:"收盘确认",retest:"收盘确认后回踩"}[boundary.confirmation];
    return [config.candle?.timeframe, basis, boundary.direction==="above"?"向上":"向下", mode,
      rule.boundary?.expired?"等待已到期":rule.boundary?.armed && rule.state==="waiting"?"等待回踩":null].filter(Boolean).join(" · ");
  }
  if (config?.protection) {
    const p = config.protection;
    if (p.once_at) return [config.candle?.timeframe, stopSummary(p)].filter(Boolean).join(" · ");
    return [config.candle?.timeframe, {immediate:"立即启动",above:"价格 ≥",below:"价格 ≤",r:"达到"}[p.start],
      rule.level, p.mode==="candle" && ("偏移 "+(p.offset??0)),p.atr && p.atr+" × ATR"+(p.atr_period??14)].filter(Boolean).join(" · ");
  }
  if (rule.trigger_kind) return [rule.exit_condition?.candle?.timeframe, triggerNames[rule.trigger_kind],
    rule.level, rule.exit_condition?.execute_at && displayTime(rule.exit_condition.execute_at),
    rule.exit_condition?.after_bars && `第 ${rule.exit_condition.after_bars} 根`].filter(Boolean).join(" · ");
  return [rule.side, rule.comparison, displayDecimal(rule.level, rule.price_places ?? 0)].filter(Boolean).join(" ");
}

export function ruleAction(rule: RuleFact, plan: Plan) {
  if (!rule.targets?.length) return rule.close_lots ? "平仓 " + displayDecimal(rule.close_lots, 2) + " 手" : describe(rule, plan);
  const quantities = rule.targets.map(item => item.close_lots == null ? NaN : Number(item.close_lots));
  return (rule.portion ? rule.label : "整组平仓") + " · " + rule.targets.length + " 笔" +
    (quantities.every(Number.isFinite) ? " · " + displayDecimal(quantities.reduce((sum, lots) => sum + lots, 0).toFixed(10), 2) + " 手" : "");
}

function portionSummary(rule:RuleFact) {
  const progress=rule.portion?.progress;
  if(!progress)return null;
  const names={confirmed:"已平",pending:"待核对",failed:"未成交",unsent:"未发送"};
  return (Object.keys(names) as (keyof typeof names)[]).filter(k=>Number(progress[k])>0)
    .map(k=>names[k]+" "+displayDecimal(progress[k],2)+" 手").join(" · ");
}

export function AllocationSummary({plan}:{plan:Plan}) {
  const a=plan.allocation;
  if(!a)return null;
  const lots=(value:string)=>displayDecimal(value,2);
  const amounts=(item:typeof a | (typeof a.members)[number])=>[
    "基准 "+lots(item.baseline),"已平 "+lots(item.confirmed),
    item.verified && Number(item.other_closed)>0 && "其他退出 "+lots(item.other_closed),
    Number(item.pending)>0 && "待核对 "+lots(item.pending),
    item.verified ? "剩余 "+lots(item.remaining) : "余量待核对",
  ].filter(Boolean).join(" · ");
  return <details className="oms-allocation" aria-label="分批退出汇总">
    <summary>
      <span><strong>{a.historical?"交接时分批退出":"分批退出"} · {a.completed}/{a.count} 份已完成</strong><ChevronRight size={18} aria-hidden="true"/></span>
      <small>{amounts(a)}（手）</small>
    </summary>
    <small>{a.conditions} 条条件 · 已预留 {a.reserved} 份</small>
    {a.members.map(item=><div key={item.position_id}>
      <strong>#{item.ticket}</strong>{item.sl && <small> · 止损 {price(item.sl)}</small>}
      <small>{amounts(item)}（手）</small>
      {!!item.schedule.length && <small>各份手数 · {item.schedule.map(lots).join(" / ")}</small>}
    </div>)}
  </details>;
}

export function PortionList({plan,navigate}:Pick<Props,"plan"|"navigate">) {
  const allocations=(plan.rules??[]).filter(r=>r.portion).sort((a,b)=>a.portion!.number-b.portion!.number);
  if(!allocations.length)return null;
  return <section className="group" aria-label="分批进度">
    {allocations.map(rule=><button key={rule.step_id} className="row" onClick={()=>navigate("rule",ruleQuery(rule))}>
      <span><b>{rule.label} · {status(rule)}</b><br/><small>{portionSummary(rule)}</small></span><ChevronRight size={16}/>
    </button>)}
  </section>;
}

export function PlanDetailLinks({version,navigate}:{version:number;navigate:Props["navigate"]}) {
  return <section className="group" aria-label="计划详情入口">
    <button className="row" onClick={()=>navigate("timeline")}><History size={19}/><b>过程记录</b><small>依据与回执</small><ChevronRight size={16}/></button>
    <button className="row" onClick={()=>navigate("versions")}><BookOpen size={19}/><b>交易思路与版本</b><small>v{version}</small><ChevronRight size={16}/></button>
  </section>;
}

function pendingChanges(plan:Plan, module:string) {
  if (!plan.approved_spec || plan.approved_version===plan.version ||
      (plan.workflow && !plan.workflow.candidate_version)) return [];
  const belongs=(s:Plan["spec"]["steps"][number])=>(s.defensive?"protection":s.module)===module;
  const old=new Set(plan.approved_spec.steps.filter(belongs));
  const changes:string[]=[];
  const text=(s:Plan["spec"]["steps"][number])=>ruleValues(s).map(([,v])=>v).filter(Boolean).join(" · ");
  for(const step of plan.spec.steps.filter(belongs)){
    const prior=[...old].find(s=>s.id===step.id || (s.rule_id && s.rule_id===step.rule_id));
    if(prior)old.delete(prior);
    if(!prior || text(prior)!==text(step))changes.push((prior?"修改":"新增")+" · "+text(step));
  }
  for(const removed of old)changes.push("移除 · "+text(removed));
  return changes;
}

export default function PlanOverview({watchHero,cached,plan,currency,navigate,onAdd,disabled,rulesOnly}:Props) {
  const orders=plan.broker_review!.orders;
  const [selected,select]=useState("");
  const rules = plan.rules ?? [];
  const eligible = rules.filter(r => r.ticket && orders.some(o => o.ticket === r.ticket));
  const pending = waitingRules(plan);
  const inFlight = ["queued","receipt"].includes(plan.workflow?.phase ?? "");
  const common = inFlight ? planPresentation(plan).detail : managedAction(plan);
  const next = !inFlight && pending.length === 1 ? pending[0] : undefined;
  const ticket=orders.find(o=>o.ticket===selected)?.ticket??next?.ticket??orders[0].ticket;
  const current=orders.find(o=>o.ticket===ticket)!;
  const rows=eligible.filter(r=>r.ticket===ticket);
  const quotePrice=(v:string,r=next)=>displayDecimal(v,r?.price_places??0);
  const ticketPrice=(v:string)=>quotePrice(v,rows[0]);
  const value=Number(next?.progress_r),goal=next?targetR(next,plan):0;
  const progress=Number.isFinite(value)&&goal>0;
  const protectedNow=(Number(current.sl)-Number(current.open_price))*(current.order_type==="buy"?1:-1)>=0&&Number(current.sl)>0;
  const totalLots=orders.reduce((sum,o)=>sum+Number(o.lots),0);
  const pnlSummary=summarizePnl(orders);
  const pnl=pnlSummary.missing?null:Number(pnlDecimal(pnlSummary.total));
  const reveal=(r:RuleFact)=>navigate("rule", ruleQuery(r));
  return <div className="oms-overview">
    {!rulesOnly && (watchHero ?? <section className="hero" aria-label="计划状态">
      {plan.state==="paused_entries" && <div className="pause-note">入场已暂停 · 已有持仓的管理规则继续有效</div>}
      {onAdd ? <div className="focus">
        <span className="spread"><span className="trade-gain">入场已完成</span><small>MT4 已确认</small></span>
        <strong className="focusTitle">仅券商止损</strong>
        <span className="muted">{plan.state==="expired"?"管理已到期，持仓仍在。请审阅原规则并选择如何继续管理。":"尚未设置后续动作，可为已成交的持仓添加保护和退出规则。"}</span>
        <Button variant="outline" className="add-rules" disabled={disabled} onClick={onAdd}>添加管理规则</Button>
      </div> : next ? <button className="focus" type="button" onClick={()=>reveal(next)}>
        <span className="spread"><span className="kicker"><span className="pulse"/>
          {cached?"上次记录":next.state==="stale"?"等待最新报价":"下一步"}{orders.length>1&&" · #"+next.ticket}</span>
          {progress&&<span className="muted">{cached?"上次":"当前"} <b className="blue">{value.toFixed(2)}R</b></span>}</span>
        <span className="focusTitle">{ruleAction(next, plan)}<ChevronRight size={19}/></span>
        <span className="muted"><span>{ruleCondition(next)}</span>
          {next.quote&&<span>{cached?"上次":"当前"} {quotePrice(next.quote)}</span>}</span>
        {progress&&<>
          <span className="track" style={{"--progress":Math.max(0,Math.min(1,value/goal))*100+"%"} as CSSProperties}
            role="img" aria-label={`当前 ${value.toFixed(2)}R，目标 ${goal}R`}>
            <span className="bar"/><i className="point"/>{goal>1&&<i style={{left:100/goal+"%"}} className="tick"/>}
          </span><span className="scale"><span>入场 0R</span>{goal===2&&<span>1R{protectedNow&&next.ticket===ticket?" 已保本":""}</span>}<span>{goal}R 触发</span></span>
        </>}
      </button> : pending.length > 1 ? <button className="focus" onClick={() => navigate("rules")}>
        <span className="kicker">{cached?"上次记录":"下一步"}</span>
        <span className="focusTitle">{common || ruleAction(pending[0], plan)}<ChevronRight size={19}/></span>
        <small>{common ? "查看各笔持仓与触发条件" : ruleCondition(pending[0])+" · 查看全部规则"}</small>
      </button> : <div className="focus"><strong>{common || plan.supervision?.next_action || plan.watch?.next || "查看当前持仓"}</strong></div>}
      <button className="metrics" type="button" onClick={()=>navigate("positions")}>
        <span><small>管理持仓</small><strong>{orders.length} 笔 · {displayDecimal(totalLots.toFixed(10),2)} 手</strong></span>
        <span><small>{cached?"快照止损":"有效止损"}</small><strong>{orders.length>1?"逐笔查看":Number(current.sl)>0?ticketPrice(current.sl):"未设置"}</strong></span>
        <span><small>净浮盈亏 · {currency}</small><strong style={{color:pnl==null?undefined:pnl<0?"var(--down)":"var(--up)"}}>
          {pnl==null?"待核对":(pnl>0?"+":"")+money(pnl.toFixed(2))}</strong></span><ChevronRight size={15}/>
      </button>
    </section>)}
    <AllocationSummary plan={plan}/>
    <div className="spread"><strong>计划规则</strong>{orders.length>1?
      <MobileSelect label="查看持仓规则" value={ticket} onChange={select} items={orders.map(o=>({value:o.ticket,label:"#"+o.ticket}))}/>:
      <small>当前 v{plan.approved_version}</small>}</div>
    <section className="group">
      {modules.map(([key,title,Icon])=>{
        const items=rows.filter(r=>(r.defensive ? "protection" : r.module)===key);
        const rule=items.find(r=>r.state==="waiting")??items[0];
        const entry=key==="entry";
        const scales=key==="add" ? scaleSteps(plan,ticket) : [];
        if(watchHero&&key==="add"&&!items.length&&!scales.length)return null;
        const fixed=watchHero&&!items.length&&!plan.managed_positions?.find(item=>item.ticket===ticket)?.original_fill_guard&&key==="protection"&&Number(current.sl)>0;
        const takeProfit=watchHero&&!items.length&&key==="exit"&&Number(current.tp)>0;
        const scaleLabels=[...new Set(scales.map(s=>scaleStatus(plan,s)))];
        const identity = plan.managed_positions?.find(item => item.ticket === ticket);
        const originalGuard = key==="protection" ? identity?.original_fill_guard : undefined;
        const external = identity?.source_plan_id === null;
        const sourceLabel = external ? "已接管" : identity?.source_plan_id && identity.source_plan_id !== plan.id ? "来源计划成交" : "已成交";
        const openRule = () => {
          const query = new URLSearchParams({module:key});
          if (identity?.position_id) query.set("position", identity.position_id);
          else query.set("ticket", ticket);
          if (items.length === 1 && !originalGuard) query.set("step", items[0].step_id);
          navigate("rule", query);
        };
        const ruleHint=takeProfit?"券商止盈 "+ticketPrice(current.tp!):fixed?"券商止损 "+ticketPrice(current.sl):onAdd&&key==="protection"?"券商止损 "+ticketPrice(current.sl):entry?ticketPrice(current.open_price)+" · "+displayDecimal(current.lots,2)+" 手":key==="protection"&&protectedNow&&rule&&["succeeded","completed"].includes(rule.state)&&items.length===1?((Number(current.sl)===Number(current.open_price)?"保本":"已保护")+" · 止损 "+ticketPrice(current.sl)):items.map(r=>
          (targetR(r,plan)?targetR(r,plan)+"R":ruleCondition(r))+" "+describe(r,plan)).join(" · ");
        const hint = originalGuard ? [
          "原成交柱保护 · "+originalGuard.timeframe, rule && originalGuardStatus(originalGuard.status), ruleHint,
        ].filter(Boolean).join(" · ") : ruleHint;
        const changes = key==="protection"||key==="exit" ? pendingChanges(plan,key) : [];
        return <div className="rule" key={key}>
          <button className="row" type="button" data-tone={entry||["succeeded","completed"].includes(rule?.state)?"done":rule?.state} onClick={openRule}>
            <Icon size={19}/><span><b>{title}</b>{hint&&<small>{hint}</small>}</span>
            <span className="rowVal">{entry?sourceLabel:takeProfit?"固定止盈":fixed?"固定止损":rule?status(rule):originalGuard?originalGuardStatus(originalGuard.status):scaleLabels.length?(scaleLabels.length===1?scaleLabels[0]:"查看各规则"):"未设置"}</span><ChevronRight size={16}/>
          </button>
          {!!changes.length && <div className="plan-rule-changes">
            <b>计划 v{plan.version} 待批准</b>
            {changes.map((text,i)=><div key={i}>{text}</div>)}
          </div>}
        </div>;
      })}
    </section>
    {!rulesOnly && <PlanDetailLinks version={plan.version} navigate={navigate}/>}
  </div>;
}


function scaleSteps(plan:Plan,ticket?:string|null) {
  const spec = plan.approved_spec;
  if(!spec || !ticket) return [];
  return spec.steps.filter(step=>{
    if(!step.condition?.scale) return false;
    const alias = step.trigger ?? "";
    const id = spec.positions?.[alias] ?? plan.conditions?.find(c=>
      c.step_id===step.id && c.version===plan.approved_version)?.evidence.reference;
    if(id) return plan.managed_positions?.some(pos=>pos.position_id===id && pos.ticket===ticket) ||
      plan.broker_review?.orders.some(o=>o.ticket===ticket && o.position?.position_id===id);
    const source = spec.external?.[alias]?.ticket ?? spec.attached?.ticket;
    return source ? source===ticket : plan.broker_review?.orders.length===1;
  });
}

export function ruleContext(plan: Plan, params: URLSearchParams) {
  const position = params.get("position");
  const ticket = position ? plan.managed_positions?.find(item => item.position_id === position)?.ticket ??
    plan.broker_review?.orders.find(item=>item.position?.position_id===position)?.ticket : params.get("ticket");
  const order = plan.broker_review?.orders.find(item => item.ticket === ticket);
  const module = params.get("module");
  const title = modules.find(([key]) => key === module)?.[1];
  return {order, ticket, module, title};
}

export function PlanRuleDetail({ plan, params, navigate, footer, openOrder, disabled, batch, openPlan }: {
  plan: Plan; params: URLSearchParams; navigate: Navigate; footer?: HTMLDivElement | null;
  openOrder?(order: import("./trading").Order): void; disabled?: boolean; batch?: boolean; openPlan?(id:string):void;
}) {
  const positionId = params.get("position");
  const {order, ticket, module, title = "计划规则"} = ruleContext(plan, params);
  const step = params.get("step");
  const related = (plan.rules ?? []).filter(rule => positionId && rule.position_id
    ? rule.position_id === positionId : ticket ? rule.ticket === ticket : !positionId);
  const rules = related.filter(rule =>
    (!module || (rule.defensive ? "protection" : rule.module) === module) && (!step || rule.step_id === step));
  const matching = (plan.approved_spec ?? plan.spec).steps.filter(item => item.id === step);
  const identity = plan.managed_positions?.find(item => item.ticket === ticket) ?? order?.position;
  const active = rules.find(r => r.state === "waiting") ?? rules[0];
  const initial = identity?.initial_sl ?? related.find(r=>r.initial_sl)?.initial_sl;
  const original = identity?.original_lots;
  const places = Math.min(10, related.find(r=>r.price_places)?.price_places ?? Math.max(decimalPlaces(order?.open_price),decimalPlaces(initial)));
  const risk = order && Number(initial)>0 ? Math.abs(Number(order.open_price)-Number(initial)) : 0;
  const progress = related.filter(r=>r.progress_r!=null).sort((a,b)=>(b.observed_at??0)-(a.observed_at??0))[0]?.progress_r;
  const entry = module === "entry";
  const originalGuard = module==="protection" && !step
    ? plan.managed_positions?.find(item=>item.ticket===ticket)?.original_fill_guard : undefined;
  const originalOnly = !!originalGuard && !rules.length;
  const locked = entry || originalOnly || (module === "protection" && rules.length>0 && rules.every(r=>["completed","succeeded"].includes(r.state)));
  const scale = module==="add" ? scaleSteps(plan,ticket).filter(s=>!step || s.id===step) : undefined;
  const configured = !!(originalGuard || rules.length || matching.length || scale?.length);
  const action = active && [targetR(active,plan) ? targetR(active,plan)+"R" : "",describe(active,plan)].filter(Boolean).join(" ");
  const native=!configured&&order&&(module==="exit"&&Number(order.tp)>0?"券商止盈 "+displayDecimal(order.tp!,places):
    module==="protection"&&Number(order.sl)>0?"券商止损 "+displayDecimal(order.sl,places):undefined);
  const summary = native || (entry ? (identity?.source_plan_id===null?"已接管":"已成交") : active ? status(active)+" · "+action : originalGuard ? originalGuardStatus(originalGuard.status) : configured?"已设置":"未设置");
  const needsHandoff = module==="add" && !batch;
  const note = native?"以该笔持仓的券商快照为准。":entry ? "成交事实已锁定，调整规则和转交都不会重新开仓。" :
    originalOnly ? "按原批准版本执行。这里只显示保护依据，不会重复设置止损。" :
    locked ? "保护规则已完成，风险基准仍沿用原始止损。" :
    needsHandoff && !configured ? "此持仓需通过转交管理添加加仓规则。审阅并批准后才会生效。" :
    !configured ? (module==="add" ? "追加仓位需要设置加仓条件和独立的初始止损。" : "可在调整计划中添加规则，审阅并批准后生效。") :
    rules.length>1 ? "共 "+rules.length+" 条规则，以下分别显示执行状态与依据。" :
    active?.targets?.length ? "整组判断触发条件，逐笔核对执行结果。" :
    active && ["Ask","Bid"].includes(active.side) && !active.trigger_kind ?
      (order?.order_type==="buy"?"多单":"空单")+"按 "+active.side+" 判断，按本笔持仓的条件执行。" :
    active ? ruleCondition(active) : "加仓条件与风险上限以批准版本为准。";
  const BannerIcon = locked ? CircleCheck : Clock3;
  const origin = identity?.source_plan_id;
  const viewOnly = locked || plan.state==="archived" || (module==="add" && configured);
  const protectionEvents = module==="protection" && ticket ? plan.timeline?.filter(e=>
    ["capture_protection_noop","capture_protected"].includes(e.kind) && String(e.payload.ticket)===ticket) : undefined;
  const px = (value: string, rule: RuleFact) => displayDecimal(value, rule.price_places ?? places);
  const fact = (label: string, value?: string | null) => value ? <div><dt>{label}</dt><dd>{value}</dd></div> : null;
  return <div className="mobile-trading plan-rule-evidence">
    {order && <div className="rule-banner" data-locked={locked}>
      <BannerIcon size={18}/><div><strong>{summary}</strong><p>{note}</p></div>
    </div>}
    {order && entry && <section><h3>成交与回执</h3>
      <dl>
        {fact("方向与手数",(order.order_type.startsWith("buy")?"买入 ":"卖出 ")+displayDecimal(original || order.lots,2)+" 手")}
        {fact("成交价",displayDecimal(order.open_price,places))}
        {fact(identity?.risk_basis==="adoption"?"接管止损":"初始止损",initial && displayDecimal(initial,places))}
        {fact("成交时间",order.open_time)}
        {fact("MT4 订单","#"+order.ticket)}
      </dl>
      {origin && origin!==plan.id && openPlan && <Button variant="outline" onClick={()=>openPlan(origin)}>查看来源计划</Button>}
    </section>}
    {order && entry && origin===plan.id && plan.approved_entry_summary && <section>
      <h3>入场依据</h3><dl>{fact("参考条件",plan.approved_entry_summary.basis)}{fact("触发方式",plan.approved_entry_summary.trigger)}</dl>
    </section>}
    {scale?.map(item=>{
      const last=plan.conditions?.find(c=>c.version===plan.approved_version && c.step_id===item.id)?.evidence.last_result;
      return <div key={item.id}><strong>加仓 · {scaleStatus(plan,item)}</strong>
        {last && <p>上次执行 · {scaleReason(last.reason)} · {displayTime(last.at,true)}</p>}
        <ScaleSummary step={item}/></div>;
    })}
    {originalGuard && order && <section>
      <h3>原成交柱保护 · v{originalGuard.version}</h3>
      <dl>
        {fact("触发条件",originalGuard.timeframe+" · 只收紧一次")}
        {fact("保护依据",order.order_type==="buy"?"成交柱低点 − 0.3 × ATR14":"成交柱高点 + 0.3 × ATR14")}
        {fact("保护状态",originalGuardStatus(originalGuard.status))}
      </dl>
    </section>}
    {rules.map(rule => <section key={rule.step_id + ":" + (rule.position_id || rule.ticket)}>
      <h3>{["completed","succeeded"].includes(rule.state)?"执行记录":"触发依据"}{rules.length>1 && " · "+status(rule)}</h3>
      <dl>
        {fact(rule.side==="Ask" || rule.side==="Bid" ? "观测 "+rule.side : "观测报价", rule.quote && px(rule.quote, rule))}
        {fact("触发条件", ruleCondition(rule))}
        {rule.exit_offset && fact("价格偏移",rule.exit_offset.base+" · "+rule.exit_offset.multiplier+" × "+rule.exit_offset.timeframe+" ATR14")}
        {rule.exit_window_seconds && fact("执行窗口",rule.exit_window_seconds+" 秒")}
        {rule.exit_signal?.execution_deadline && fact("派发截止",displayTime(rule.exit_signal.execution_deadline,true))}
        {fact("核实时间", rule.portion && displayTime(rule.portion.verified_at))}
        {fact("分批进度", portionSummary(rule))}
        {fact("报价时间", rule.observed_at ? displayTime(rule.observed_at, true) : undefined)}
        {rule.state==="waiting" && rule.quote && !rule.trigger_kind && ["≤","≥"].includes(rule.comparison) && Number(rule.level)>0 &&
          fact("距离触发", (Number(rule.level)-Number(rule.quote))*(rule.comparison==="≤"?-1:1)<=0 ?
            "该次报价已达条件" : Math.abs(Number(rule.level)-Number(rule.quote)).toFixed(places))}
        {fact("动作",ruleAction(rule,plan))}
        {module==="exit" && original && fact("原仓基数",displayDecimal(original,2)+" 手")}
        {fact("管理截止",plan.approved_spec && (plan.approved_spec.management_end==="until_flat"?"至全部平仓":displayTime(plan.approved_spec.expires_at,true)))}
        {fact("实际入场", rule.entry && px(rule.entry, rule))}
        {fact("风险基准止损", rule.initial_sl && px(rule.initial_sl, rule))}
        {fact("券商止盈", rule.current_tp != null ? Number(rule.current_tp) ? px(rule.current_tp, rule) : "未设置" : undefined)}
        {fact("保护状态", rule.trail && ({armed:"等待下一根确认收盘",preserved:"保留原止损",confirmed:"券商止损已更新"}[rule.trail.state] || labels[rule.trail.state] || "待核对"))}
        {fact("本次保护价", rule.trail?.stop)}
        {fact("数量", rule.quantity_issue ? "减仓量或余仓待核对" : null)}
      </dl>
      {rule.targets?.map(target => <p key={target.ticket}>#{target.ticket} · {target.close_lots != null ? (target.confirmed ? "已平 " : ["rejected","expired"].includes(target.state??"") ? "未成交 " : target.command_id ? "待核对 " : "预计平仓 ") + displayDecimal(target.close_lots, 2) + " 手" : "等待核对数量"}</p>)}
      {rule.command_id && <Button variant="outline" onClick={() => navigate("event", new URLSearchParams({command: rule.command_id!}))}>查看原指令</Button>}
    </section>)}
    {!rules.length && !scale?.length && matching.map(item => <section className="plan-detail-card" key={item.id}>
      <h3>{title}</h3><p>{item.intent.symbol} · {item.intent.action}</p>
      <dl className="mobile-facts">{fact("参考价", item.intent.price)}{fact("计划止损", item.intent.sl)}{fact("阈值", item.condition?.threshold)}</dl>
    </section>)}
    {protectionEvents?.map(event=><button key={event.id} className="rule-proof"
      onClick={()=>navigate("event",new URLSearchParams({id:event.id}))}>
      <ShieldCheck size={19}/><span>成交柱保护 · {event.kind==="capture_protected"?"已执行":"保留原止损"}
        <small>{displayTime(event.observed_at,true)} · 查看判断依据</small></span><ChevronRight size={16}/>
    </button>)}
    {order && <section><h3>风险基准</h3><dl>
      {fact(identity?.risk_basis==="adoption"?"接管 1R":"原始 1R",risk ? risk.toFixed(places) : "待核对")}
      {fact("当前进度",progress && (Number(progress)>0?"+":"")+Number(progress).toFixed(2)+"R")}
      {fact("有效止损",Number(order.sl)>0?displayDecimal(order.sl,places):"待核对")}
    </dl></section>}
    {footer && order && openOrder && createPortal(<Button className="rule-detail-action"
      disabled={!viewOnly && disabled} onClick={()=>viewOnly ? openOrder(order) : needsHandoff ?
        navigate("transfer",new URLSearchParams({ticket:order.ticket,module:"add"})) :
        navigate("edit",new URLSearchParams({module:module??"",ticket:order.ticket}))}>
      {viewOnly?"查看关联订单":needsHandoff?"转交并添加加仓规则":(configured?"调整":"添加")+title+"规则"}
    </Button>,footer)}
    {!rules.length && !matching.length && !order && <p role="status">当前没有可核实的规则详情。</p>}
  </div>;
}
