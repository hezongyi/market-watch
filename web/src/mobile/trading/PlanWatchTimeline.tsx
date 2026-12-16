import { CircleAlert, CircleCheck } from "lucide-react";
import { displayDecimal, price } from "./format";
import { displayTime } from "../displayTime";
import TradingDisclosure from "./TradingDisclosure";
import { actions, eventLabels, type Plan, type TradingEvent } from "./trading";

const controls: Record<string, string> = {
  activate: "已启用值守", pause_entries: "已暂停新增入场", stop_management: "已停止动态管理",
};

function eventLabel(event: TradingEvent, plan: Plan) {
  const control = event.kind === "plan_control" && controls[String(event.payload?.control)];
  const command = event.command_id && plan.commands.find(c => c.id === event.command_id);
  const action = command && actions[command.payload.action];
  return (control || eventLabels[event.kind] || event.kind) + (action ? " · " + action : "");
}

const reasons:Record<string,string>={
  REDUCTION_PRIORITY:"减仓优先，本次不再加仓",CLOSE_PRIORITY:"清仓优先，跳过重复动作",
  GROUP_EXIT_PRIORITY:"整组退出优先",MANUAL_REDUCTION:"已按手工减仓更新余量，冲突规则停用",
  verified_flat:"券商已确认全部平仓",QUOTE_STALE:"报价已过期，等待新报价",
  RESULT_UNKNOWN:"回执待核对，请勿重复提交",ALREADY_PROTECTED:"已有止损提供同等或更强保护",
};

function protectionFacts(plan:Plan, event:TradingEvent) {
  const missing="当时未记录";
  const step=plan.approved_spec?.steps.find(s=>s.condition?.capture);
  const rows=plan.conditions?.filter(c=>step && c.step_id===step.id && c.version===plan.approved_version &&
    c.evidence.ticket && c.evidence.ticket===event.payload.ticket &&
    (event.kind==="capture_protection_noop" ? c.evidence.protection_status==="no_improvement" &&
     c.evidence.protection_sl===event.payload.target_sl : c.evidence.protection_status==="done"));
  const evidence=rows?.length===1?rows[0].evidence:undefined;
  const bar=evidence?.breakout_bar;
  const confirmed=bar?.source_confirmed===true;
  const high=confirmed&&bar.high!=null?String(bar.high):missing;
  const period=confirmed&&bar.start!=null&&bar.end!=null?displayTime(bar.start,true)+" 至 "+displayTime(bar.end,true):missing;
  const atr=evidence?.breakout_atr;
  const items=["成交柱 "+period, "柱高 "+high+" · ATR14 "+(atr??missing)];
  if (step && evidence?.protection_sl)
    items.push("柱高 + 0.3 × ATR14，按最小报价单位向上取整至 "+price(evidence.protection_sl));
  if(evidence?.protection_revision!=null)items.push("保护行情修订 "+evidence.protection_revision);
  return items;
}

function decision(e:TradingEvent, plan:Plan){
  const p=e.payload??{};
  const facts:string[]=[];
  if(typeof p.version==="number") facts.push("版本 "+p.version);
  if(typeof p.ticket==="string") facts.push("#"+p.ticket);
  if(typeof p.reason==="string" && reasons[p.reason])facts.push(reasons[p.reason]);
  if(e.kind==="capture_protection_noop" && typeof p.current_sl==="string" && typeof p.target_sl==="string"){
    facts.push("原止损 "+price(p.current_sl)+"，候选止损 "+price(p.target_sl));
    facts.push("候选价没有收紧风险，本次保留原止损，单次保护检查已结束。");
  }
  if(e.kind==="capture_protection_noop" || e.kind==="capture_protected")
    facts.push(...protectionFacts(plan,e));
  if(e.kind==="command_unknown")facts.push("等待按原指令核对，切勿重复提交。");
  return facts;
}

export default function PlanWatchTimeline({ plan,next }: { plan: Plan; next?():void }) {
  const waiting=next?plan.rules?.find(r=>r.state==="waiting"):undefined;
  const check = plan.supervision;
  const events = (plan.timeline || []).filter(e => Number.isFinite(e.observed_at)).map(e => ({
    id:e.id, facts:decision(e,plan), command:e.command_id, label: eventLabel(e, plan), at: e.observed_at, kind: e.kind,
  })).sort((a, b) => b.at - a.at);
  const hasChecks = check?.last_checked_at != null || check?.last_evaluated_at != null;
  if (!events.length && !hasChecks && !waiting) return null;

  function history(nodes: typeof events) {
    return <ol className="plan-watch-timeline">{nodes.map(node => {
      const warning = ["command_unknown", "command_rejected", "management_blocked", "protection_changed"].includes(node.kind);
      const Icon = warning ? CircleAlert : CircleCheck;
      return <li key={node.id} data-state={warning ? "review" : "done"}>
        <Icon aria-hidden="true" /><span>
          {node.facts.length || node.command ? <details>
            <summary>{node.label}</summary>
            {node.facts.map((fact,i)=><p key={i}>{fact}</p>)}
            {node.command&&<p className="trading-hash">指令 {node.command}</p>}
          </details>:node.label}
          <time>{displayTime(node.at, true)}</time>
        </span>
      </li>;
    })}</ol>;
  }
  return <section className="plan-watch-progress" aria-label="值守记录">
    <h3>值守记录</h3>
    {waiting&&<button className="timeline-next" onClick={next}>
      <small>下一步</small>
      <b>{waiting.close_lots?"平仓 "+displayDecimal(waiting.close_lots,2)+" 手":waiting.label}</b>
      <small>{waiting.side} {waiting.comparison} {displayDecimal(waiting.level,waiting.price_places??0)}</small>
    </button>}
    {!!events.length && history(events.slice(0, 3))}
    {(events.length > 3 || hasChecks) && <TradingDisclosure title="更多值守记录">
      {events.length > 3 && history(events.slice(3))}
      {hasChecks && <dl className="mobile-facts">
        {check?.last_checked_at != null && <div><dt>最近检查</dt><dd>{displayTime(check.last_checked_at, true)}</dd></div>}
        {check?.last_evaluated_at != null && <div><dt>最近评估</dt><dd>{displayTime(check.last_evaluated_at, true)}</dd></div>}
      </dl>}
    </TradingDisclosure>}
  </section>;
}
