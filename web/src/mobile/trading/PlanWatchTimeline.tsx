import { CircleAlert, CircleCheck, Clock3, ShieldCheck } from "lucide-react";
import { displayTime } from "../displayTime";
import { planPresentation } from "./planPresentation";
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

export default function PlanWatchTimeline({ plan }: { plan: Plan }) {
  const check = plan.supervision;
  const row = planPresentation(plan);
  const review = row.tone === "unknown" || row.tone === "review";
  const blocked = row.tone === "blocked";
  const next = review || blocked || check?.status === "pending" ? row.detail : check?.next_action || plan.watch?.next;
  const waiting = check?.status === "waiting" ? row.detail : undefined;
  const at = !review && !blocked && next && next === plan.watch?.next ? plan.watch.next_at : undefined;
  const events = (plan.timeline || []).filter(e => Number.isFinite(e.observed_at)).map(e => ({
    id: e.id, label: eventLabel(e, plan), at: e.observed_at, kind: e.kind,
  }));
  if (check?.last_checked_at != null)
    events.push({ id: "checked", label: "最近检查", at: check.last_checked_at, kind: "check" });
  if (check?.last_evaluated_at != null)
    events.push({ id: "evaluated", label: "最近评估", at: check.last_evaluated_at, kind: "evaluation" });
  events.sort((a, b) => b.at - a.at);
  if (!events.length && !next && !waiting) return null;

  const Current = review || blocked ? CircleAlert : row.tone === "protect" ? ShieldCheck : Clock3;
  function history(nodes: typeof events) {
    return <ol className="plan-watch-timeline">{nodes.map(node => {
      const warning = ["command_unknown", "command_rejected", "management_blocked", "protection_changed"].includes(node.kind);
      const Icon = warning ? CircleAlert : CircleCheck;
      return <li key={node.id} data-state={warning ? "review" : "done"}>
        <Icon aria-hidden="true" /><span>{node.label}<time>{displayTime(node.at, true)}</time></span>
      </li>;
    })}</ol>;
  }
  return <section className="plan-watch-progress" aria-label="值守进度">
    <h3>值守进度</h3>
    {(next || waiting) && <div className="plan-watch-current" data-state={review || blocked ? "review" : "current"}>
      <Current aria-hidden="true" />
      <span>{review ? "待人工核对 · " : blocked ? "值守异常 · " : "下一步 · "}{waiting || next}{at != null && <time>预计 {displayTime(at, true)}</time>}</span>
    </div>}
    {row.tone === "unknown" && <p role="alert">请先核对 MT4 当前订单和历史，再查看执行记录。确认前请勿重复提交。</p>}
    {history(events.slice(0, 3))}
    {events.length > 3 && <TradingDisclosure title="更早记录" meta={String(events.length - 3)}>
      {history(events.slice(3))}
    </TradingDisclosure>}
  </section>;
}
