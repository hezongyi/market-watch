import { ChevronRight, FilePenLine, History, ListChecks } from "lucide-react";
import type { ReactNode } from "react";
import { displayTime } from "../displayTime";
import type { Plan, Spec, TradingEvent } from "./trading";
import "./plan-versions.css";

function ruleHint(spec: Spec) {
  const names = {entry:"入场", protection:"保护", add:"加仓", exit:"平仓"};
  const parts = spec.steps.map(step => {
    const module = step.defensive ? "protection" : step.module ??
      ({open:"entry",cancel:"entry",modify:"protection",close:"exit"} as const)[step.intent.action];
    const {condition, intent} = step;
    if (condition?.source==="mt4_r_v1" && condition.kind==="at_or_above" && condition.threshold) {
      const trigger = Number(condition.threshold)+"R ";
      if (intent.sl_policy==="entry_break_even_v1") return trigger+"保本";
      if (intent.action==="close" && intent.original_fraction) {
        const share = intent.original_fraction;
        return trigger+(Number(share)===0.5 || share==="1/2" ? "平原仓一半" : "平原仓 "+share);
      }
      if (intent.close_remaining) return trigger+"平余仓";
    }
    return names[module];
  });
  if (spec.pending_scale) parts.push("加仓");
  return Array.from(new Set(parts)).join(" · ") || "查看计划内容";
}

function previousVersions(plan: Plan) {
  const events = new Map<number, TradingEvent>();
  for (const event of plan.timeline ?? []) {
    const version = event.payload.version;
    if (!["plan_saved","plan_approved","plan_applied"].includes(event.kind) ||
        typeof version !== "number" || !Number.isInteger(version) || version < 1 ||
        version >= plan.version || version === plan.approved_version ||
        (event.plan_id && event.plan_id !== plan.id)) continue;
    const previous = events.get(version);
    if (!previous || previous.observed_at < event.observed_at) events.set(version,event);
  }
  return Array.from(events).sort(([a],[b])=>b-a);
}

export default function PlanVersions({plan, waiting, expired, unbound, eventDetail, summary, templates}:{
  plan: Plan; waiting:boolean; expired:boolean; unbound:boolean;
  eventDetail(id:string):void; summary(spec:Spec):ReactNode; templates:ReactNode;
}) {
  const approved = plan.approved_version;
  const pending = approved !== plan.version;
  const current = plan.approved_spec ?? plan.spec;
  const idea = plan.spec.idea?.trim();
  const status = plan.state === "archived" ? "已归档" : !pending ? "已批准" :
    expired ? "草稿已过期" : unbound ? "待加入持仓" : approved ? "修改待批准" : plan.spec.entry_draft_v1 ? "草稿" : waiting ? "待批准" : "草稿";
  const deadline = current.management_end==="until_flat"?"至全部平仓":displayTime(current.expires_at,true);
  const note = ["completed","expired","transferred","released","archived"].includes(plan.state) ? "管理已结束" :
    plan.state === "stopped" ? "管理已停止" :
    plan.state === "paused_entries" ? "入场已暂停" :
    approved ? "账户沿用已批准的风控上限" : "批准后生效";
  function revision(version:number, spec:Spec, latest:boolean) {
    const draft = latest && pending;
    const Icon = draft ? FilePenLine : ListChecks;
    const hint = draft && approved ? "当前批准版本 v"+approved : ruleHint(spec);
    return <details key={version}>
      <summary>
        <Icon size={19}/>
        <span><b>v{version}</b> · {latest ? status : version===approved?"当前批准的规则":"历史批准内容"}
          <small>{hint}</small></span>
        <ChevronRight size={16}/>
      </summary>
      <div className="version-content">
        {!latest && spec.idea && spec.idea !== plan.spec.idea && <p className="version-idea">{spec.idea}</p>}
        {summary(spec)}
        {draft && waiting && <p>批准适用于当前账户、版本和列出的动作。Windows 离线时动态管理暂停，券商已有止损、止盈和挂单继续有效。</p>}
        {latest && templates}
      </div>
    </details>;
  }
  return <div className="mobile-trading plan-sheet plan-versions">
    <section><h3>交易思路</h3>
      <p className="version-card version-idea">{idea || "暂无交易思路"}</p>
    </section>
    <section><h3>版本记录</h3>
      <div className="version-card">
        {revision(plan.version,plan.spec,true)}
        {pending && approved != null && plan.approved_spec && revision(approved,plan.approved_spec,false)}
        {plan.past_approvals?.map(r=>revision(r.version,r.spec,false))}
        {previousVersions(plan).map(([version,event])=>
          <button key={"event-"+version} type="button" onClick={()=>eventDetail(event.id)}>
            <History size={19}/><span><b>v{version}</b> · {event.kind==="plan_saved"?"保存计划":event.kind==="plan_approved"?"批准计划":"应用修改"}
              <small>{displayTime(event.observed_at,true)}</small></span><ChevronRight size={16}/>
          </button>)}
      </div>
      <p className="version-note">{approved?"管理截止":"计划截止"} {deadline} · {note}</p>
    </section>
  </div>;
}
