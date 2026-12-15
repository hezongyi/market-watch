import { CircleAlert, CircleCheck } from "lucide-react";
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

export default function PlanWatchTimeline({ plan }: { plan: Plan }) {
  const check = plan.supervision;
  const events = (plan.timeline || []).filter(e => Number.isFinite(e.observed_at)).map(e => ({
    id: e.id, label: eventLabel(e, plan), at: e.observed_at, kind: e.kind,
  })).sort((a, b) => b.at - a.at);
  const hasChecks = check?.last_checked_at != null || check?.last_evaluated_at != null;
  if (!events.length && !hasChecks) return null;

  function history(nodes: typeof events) {
    return <ol className="plan-watch-timeline">{nodes.map(node => {
      const warning = ["command_unknown", "command_rejected", "management_blocked", "protection_changed"].includes(node.kind);
      const Icon = warning ? CircleAlert : CircleCheck;
      return <li key={node.id} data-state={warning ? "review" : "done"}>
        <Icon aria-hidden="true" /><span>{node.label}<time>{displayTime(node.at, true)}</time></span>
      </li>;
    })}</ol>;
  }
  return <section className="plan-watch-progress" aria-label="值守记录">
    <h3>值守记录</h3>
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
