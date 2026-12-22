import { useState, type CSSProperties } from "react";
import { BookOpen, ChevronRight, History, LogIn, LogOut, Layers, ShieldCheck } from "lucide-react";
import { Button } from "../components/ui/button";
import MobileSelect from "../MobileSelect";
import { displayTime } from "../displayTime";
import { displayDecimal, money, price } from "./format";
import { phases, type Plan, type RuleFact } from "./trading";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import { triggerNames } from "./PositionRules";
import type { PlanPage } from "./planRoute";
import "./plan-overview.css";

const modules = [
  ["entry","入场",LogIn],["protection","保护",ShieldCheck],["add","加仓",Layers],["exit","平仓",LogOut],
] as const;
const labels:Record<string,string> = {...phases,completed:"已完成",waiting:"等待中",paused:"已暂停",
  queued:"排队中",skipped:"仓位已平 · 未触发",deferred:"等待前置",stale:"报价过期",unverified:"待核对",interrupted:"已中断"};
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
function targetR(rule:RuleFact,plan:Plan) {
  const c=plan.approved_spec?.steps.find(s=>s.id===rule.step_id)?.condition;
  return c?.source==="mt4_r_v1"&&c.kind==="at_or_above"?Number(c.threshold):0;
}
type Navigate = (page: PlanPage, query?: URLSearchParams) => void;
type Props = { cached?: boolean; onAdd?(): void; disabled: boolean; plan: Plan; currency: string; navigate: Navigate; rulesOnly?: boolean };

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
    return [config.candle?.timeframe, {immediate:"立即启动",above:"价格 ≥",below:"价格 ≤",r:"达到"}[p.start],
      rule.level, p.mode==="candle" && ("偏移 "+(p.offset??0)),p.atr && p.atr+" × ATR"].filter(Boolean).join(" · ");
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

export default function PlanOverview({cached,plan,currency,navigate,onAdd,disabled,rulesOnly}:Props) {
  const orders=plan.broker_review!.orders;
  const [selected,select]=useState("");
  const rules = plan.rules ?? [];
  const eligible = rules.filter(r => r.ticket && orders.some(o => o.ticket === r.ticket));
  const pending = waitingRules(plan);
  const next = pending.length === 1 ? pending[0] : undefined;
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
    {!rulesOnly && <section className="hero" aria-label="计划状态">
      {plan.state==="paused_entries" && <div className="pause-note">已暂停新增入场 · 已有持仓的管理规则继续有效</div>}
      {onAdd ? <div className="focus">
        <span className="spread"><span className="trade-gain">入场已完成</span><small>MT4 已确认</small></span>
        <strong className="focusTitle">仅券商止损</strong>
        <span className="muted">{plan.state==="expired"?"管理期限已过，持仓仍在。请延长期限并审阅规则。":"尚未设置后续动作，可为已成交的持仓添加保护和退出规则。"}</span>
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
        <span className="kicker">待执行规则</span><span className="focusTitle">{pending.length} 项待满足条件<ChevronRight size={19}/></span>
        <small>{plan.supervision?.next_action || "按持仓查看触发条件"}</small>
      </button> : <div className="focus"><strong>{plan.supervision?.next_action || plan.watch?.next || "查看当前持仓"}</strong></div>}
      <button className="metrics" type="button" onClick={()=>navigate("positions")}>
        <span><small>管理持仓</small><strong>{orders.length} 笔 · {displayDecimal(totalLots.toFixed(10),2)} 手</strong></span>
        <span><small>{cached?"快照止损":"有效止损"}</small><strong>{orders.length>1?"逐笔查看":Number(current.sl)>0?ticketPrice(current.sl):"未设置"}</strong></span>
        <span><small>净浮盈亏 · {currency}</small><strong style={{color:pnl==null?undefined:pnl<0?"var(--down)":"var(--up)"}}>
          {pnl==null?"待核对":(pnl>0?"+":"")+money(pnl.toFixed(2))}</strong></span><ChevronRight size={15}/>
      </button>
    </section>}
    <AllocationSummary plan={plan}/>
    <div className="spread"><strong>计划规则</strong>{orders.length>1?
      <MobileSelect label="查看持仓规则" value={ticket} onChange={select} items={orders.map(o=>({value:o.ticket,label:"#"+o.ticket}))}/>:
      <small>当前 v{plan.approved_version}</small>}</div>
    <section className="group">
      {modules.map(([key,title,Icon])=>{
        const items=rows.filter(r=>(r.defensive ? "protection" : r.module)===key);
        const rule=items.find(r=>r.state==="waiting")??items[0];
        const entry=key==="entry";
        const identity = plan.managed_positions?.find(item => item.ticket === ticket);
        const external = identity?.source_plan_id === null;
        const sourceLabel = external ? "已接管" : identity?.source_plan_id && identity.source_plan_id !== plan.id ? "来源计划成交" : "已成交";
        const openRule = () => {
          const query = new URLSearchParams({module:key});
          if (identity?.position_id) query.set("position", identity.position_id);
          else query.set("ticket", ticket);
          if (items.length === 1) query.set("step", items[0].step_id);
          navigate("rule", query);
        };
        const hint=onAdd&&key==="protection"?"券商止损 "+ticketPrice(current.sl):entry?ticketPrice(current.open_price)+" · "+displayDecimal(current.lots,2)+" 手":key==="protection"&&protectedNow&&rule&&["succeeded","completed"].includes(rule.state)&&items.length===1?((Number(current.sl)===Number(current.open_price)?"保本":"已保护")+" · 止损 "+ticketPrice(current.sl)):items.map(r=>
          (targetR(r,plan)?targetR(r,plan)+"R":ruleCondition(r))+" "+describe(r,plan)).join(" · ");
        return <div className="rule" key={key}>
          <button className="row" type="button" data-tone={entry||["succeeded","completed"].includes(rule?.state)?"done":rule?.state} disabled={!entry&&!rule} onClick={openRule}>
            <Icon size={19}/><span><b>{title}</b>{hint&&<small>{hint}</small>}</span>
            <span className="rowVal">{entry?sourceLabel:rule?status(rule):"未设置"}</span><ChevronRight size={16}/>
          </button>
        </div>;
      })}
    </section>
    {!rulesOnly && <PlanDetailLinks version={plan.version} navigate={navigate}/>}
  </div>;
}


export function PlanRuleDetail({ plan, params, navigate }: { plan: Plan; params: URLSearchParams; navigate: Navigate }) {
  const positionId = params.get("position");
  const ticket = (positionId ? plan.managed_positions?.find(item => item.position_id === positionId)?.ticket : undefined) ?? params.get("ticket");
  const module = params.get("module");
  const step = params.get("step");
  const order = plan.broker_review?.orders.find(item => item.ticket === ticket);
  const rules = (plan.rules ?? []).filter(rule =>
    (!positionId && !ticket || rule.position_id === positionId || rule.ticket === ticket) &&
    (!module || (rule.defensive ? "protection" : rule.module) === module) && (!step || rule.step_id === step));
  const matching = (plan.approved_spec ?? plan.spec).steps.filter(item => item.id === step);
  const title = modules.find(([name]) => name === module)?.[1] ?? "计划规则";
  const px = (value: string, rule: RuleFact) => displayDecimal(value, rule.price_places ?? 0);
  const fact = (label: string, value?: string | null) => value ? <div><dt>{label}</dt><dd>{value}</dd></div> : null;
  return <div className="mobile-trading plan-rule-evidence">
    {order && <section className="plan-detail-card">
      <h3>{title} · {order.symbol}</h3><p>#{order.ticket} · {order.order_type.startsWith("buy") ? "买入" : "卖出"} · {displayDecimal(order.lots, 2)} 手</p>
      <dl className="mobile-facts">{fact("入场价", order.open_price)}{fact("有效止损", Number(order.sl) > 0 ? order.sl : "待核对")}</dl>
    </section>}
    {rules.map(rule => <section key={rule.step_id + ":" + (rule.position_id || rule.ticket)} className="plan-detail-card">
      <h3>{ruleAction(rule, plan)}</h3><p>{status(rule)}</p>
      <dl className="mobile-facts">
        {fact("触发条件", ruleCondition(rule))}
        {rule.exit_offset && fact("价格偏移",rule.exit_offset.base+" · "+rule.exit_offset.multiplier+" × "+rule.exit_offset.timeframe+" ATR14")}
        {rule.exit_window_seconds && fact("执行窗口",rule.exit_window_seconds+" 秒")}
        {rule.exit_signal?.execution_deadline && fact("派发截止",displayTime(rule.exit_signal.execution_deadline,true))}
        {fact("核实时间", rule.portion && displayTime(rule.portion.verified_at))}
        {fact("分批进度", portionSummary(rule))}
        {fact("观测报价", rule.quote && px(rule.quote, rule))}
        {fact("报价时间", rule.observed_at ? displayTime(rule.observed_at, true) : undefined)}
        {fact("实际入场", rule.entry && px(rule.entry, rule))}
        {fact("风险基准止损", rule.initial_sl && px(rule.initial_sl, rule))}
        {fact("券商止盈", rule.current_tp != null ? Number(rule.current_tp) ? px(rule.current_tp, rule) : "未设置" : undefined)}
        {fact("保护状态", rule.trail && ({armed:"等待下一根确认收盘",preserved:"保留原止损",confirmed:"券商止损已更新"}[rule.trail.state] || labels[rule.trail.state] || "待核对"))}
        {fact("本次保护价", rule.trail?.stop)}
        {fact("数量", rule.quantity_issue ? "减仓量或余仓待核对" : rule.close_lots && "按当前余量预计平仓 " + displayDecimal(rule.close_lots, 2) + " 手")}
      </dl>
      {rule.targets?.map(target => <p key={target.ticket}>#{target.ticket} · {target.close_lots != null ? (target.confirmed ? "已平 " : ["rejected","expired"].includes(target.state??"") ? "未成交 " : target.command_id ? "待核对 " : "预计平仓 ") + displayDecimal(target.close_lots, 2) + " 手" : "等待核对数量"}</p>)}
      {rule.command_id && <Button variant="outline" onClick={() => navigate("event", new URLSearchParams({command: rule.command_id!}))}>查看原指令</Button>}
    </section>)}
    {!rules.length && matching.map(item => <section className="plan-detail-card" key={item.id}>
      <h3>{title}</h3><p>{item.intent.symbol} · {item.intent.action}</p>
      <dl className="mobile-facts">{fact("参考价", item.intent.price)}{fact("计划止损", item.intent.sl)}{fact("阈值", item.condition?.threshold)}</dl>
    </section>)}
    {!rules.length && !matching.length && !order && <p role="status">当前没有可核实的规则详情。</p>}
  </div>;
}
