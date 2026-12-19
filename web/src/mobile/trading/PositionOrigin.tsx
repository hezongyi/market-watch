import { ChevronRight, LogIn, ShieldCheck } from "lucide-react";
import { Button } from "../components/ui/button";
import { price } from "./format";
import type { Plan } from "./trading";

export type PositionInfo = {
  position_id: string; group_id: string; source_plan_id: string | null; manager_plan_id: string | null;
  risk_basis?:string; original_lots: string; initial_sl: string|null; managed_version?:number; generation: number | null; status?: string;
  tickets?: { ticket: string; previous_ticket?: string }[];
  assignments?: { plan_id: string; version: number; generation: number; ended_at: number | null }[];
};

export function PositionOrigin({ position, open, plans }: {
  position: PositionInfo; open(id: string): void; plans: Plan[];
}) {
  const from = position.source_plan_id;
  const manager = position.manager_plan_id;
  const title = (id: string) => plans.find(p => p.id === id)?.spec.title ?? "查看计划";
  const tickets = [...new Set(position.tickets?.map(t => t.ticket))];
  const next=plans.find(p=>p.id===manager);
  const previous = [...new Set(position.assignments?.filter(a => a.ended_at && a.plan_id !== from &&
    a.plan_id !== manager).map(a => a.plan_id))];
  const row = (id: string | null, label: string, fallback: string, source = false) => {
    const Glyph = source ? LogIn : ShieldCheck;
    const body = <><Glyph size={17}/><span>{label}</span><strong>{id ? title(id) : fallback}</strong>{id && <ChevronRight size={15}/>}</>;
    return id ? <Button key={label+id} variant="plain" onClick={() => open(id)}>{body}</Button> : <div>{body}</div>;
  };
  return <section className="position-origin" aria-label="持仓归属">
    <strong>管理关系</strong>
    {row(from, "开仓来源", "外部订单", true)}
    {row(manager, "当前管理", position.status === "closed" ? "已平仓" : "无")}
    {next && <p>v{position.managed_version??next.approved_version} · {next.supervision?.next_action||next.watch?.next||"查看计划规则"}</p>}
    {previous.map(id => row(id, "曾管理", ""))}
    <p>原仓 {price(position.original_lots)} 手 · {position.initial_sl ? (position.risk_basis==="adoption"?"接管止损 ":position.risk_basis==="specified"?"指定基准 ":"初始止损 ")+price(position.initial_sl) : "初始止损未知"}</p>
    {tickets.length > 1 && <p>票号 {tickets.map(t => "#"+t).join(" → ")}</p>}
  </section>;
}
