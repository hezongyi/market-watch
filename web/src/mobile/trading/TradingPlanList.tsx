import { CircleAlert, CircleCheck, CirclePause, Clock3, FilePenLine, SearchCheck, ShieldCheck } from "lucide-react";
import { Button } from "../components/ui/button";
import { displayTime } from "../displayTime";
import { planPresentation } from "./planPresentation";
import type { Plan } from "./trading";

const icons = { unknown: SearchCheck, review: SearchCheck, blocked: CircleAlert, draft: FilePenLine, waiting: Clock3,
  protect: ShieldCheck, paused: CirclePause, ended: CircleCheck };

export default function TradingPlanList({ plans, counts, cursors, attentionPlanIds = new Set<string>(), countReady = true, open }: { plans: Plan[]; cursors?:Record<string,string|null>;counts?:Record<"processing"|"watching"|"ended",number>; attentionPlanIds?: Set<string>; countReady?: boolean; open(plan: Plan): void }) {
  const rows = plans.map(plan => ({ plan, ...(!plan.workflow && attentionPlanIds.has(plan.id)
    ? {group:"attention" as const,tone:"review" as const,label:"待核对",detail:"核对券商订单和保护"}
    : planPresentation(plan)) }));
  function section(group: string, title: string) {
    const items = rows.filter(row => row.group === group);
    if (!items.length) return null;
    const priority = (tone: string) => tone === "unknown" ? -1 : tone === "review" ? 0 : tone === "blocked" ? 1 : 2;
    const endedAt = (row: typeof items[number]) => row.plan.workflow?.ended_at ?? Math.max(0, ...(row.plan.timeline || []).map(event => event.observed_at || 0));
    const content = items.sort((a,b) => group === "ended"
      ? endedAt(b) - endedAt(a)
      : priority(a.tone) - priority(b.tone)).map(row => {
      const p = row.plan;
      const spec = row.tone === "draft" ? p.spec : p.approved_spec || p.spec;
      const step = spec.steps.find(s => s.intent.action === "open") || spec.steps[0];
      const side = step?.intent.order_type?.split("_")[0];
      const frame = step?.condition?.capture?.timeframe ?? step?.condition?.signal?.timeframe;
      const Icon = icons[row.tone];
      return <Button variant="ghost" key={p.id} className="trading-plan-row" onClick={() => open(p)}>
        <span className="plan-line">
          <span className="plan-instrument"><strong>{step?.intent.symbol || p.spec.title}</strong>
            {side === "buy" && <b className="trade-gain">↗ 多</b>}
            {side === "sell" && <b className="trade-loss">↘ 空</b>}{frame}</span>
          <span className="plan-status" data-tone={row.tone}><Icon aria-hidden="true" />{row.label}</span>
        </span>
        <span className="plan-line plan-detail"><span>{row.detail}</span>
          {row.at ? <time>{displayTime(row.at, true)}</time> : row.risk && <span>风险上限 ${row.risk}</span>}
        </span>
        {p.approved_version && p.approved_version !== p.version && (!p.workflow || p.workflow.candidate_version) && <span>v{p.version} 待批准 · 仍按 v{p.approved_version} 管理</span>}
        <span className="sr-only">{p.spec.title}</span>
      </Button>;
    });
    const scope=group==="watch"?"watching":group==="attention"?"processing":"ended";
    return <section data-trading-group={group} className="plan-group"><h3>{title} <small>{counts?.[group==="watch"?"watching":group==="attention"?"processing":"ended"] ?? (countReady ? items.length : "…")}</small></h3>{content}{cursors?.[scope]&&<div data-plan-page={scope} aria-hidden="true"/>}</section>;
  }
  return <div className="plan-list">
    {section("attention", "需要处理")}
    {section("watch", "正在值守")}
    {section("ended", "已结束")}
  </div>;
}
