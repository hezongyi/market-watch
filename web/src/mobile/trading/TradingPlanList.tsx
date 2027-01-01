import {api} from "../../api";
import type {PlanHistory} from "./PlanHistoryPanel";
import {money, price} from "./format";
import { WatchCard, watchCurrent, watchIssue, workerDelayed } from "./WatchCard";
import { useEffect, useState } from "react";
import { logTradingReadFailure } from "./trading";
import { StatusMark } from "./PlanStatusHelp";
import { Button } from "../components/ui/button";
import { displayOffset, displayTime, displayZone } from "../displayTime";
import { clockTime, dayKey } from "../../time/chartTime";
import { decimalUnits, fixedUnits } from "../decimalMath";
import { minuteWarning, planPresentation, versionNote } from "./planPresentation";
import type { Plan } from "./trading";

function PlanTime({at,label}:{at?:number|null;label:string}) {
  const zone=displayZone();
  const value=at ? dayKey(at,zone)+" "+clockTime(at,zone,false) : "—";
  return <time aria-label={label+" "+value}>{value}</time>;
}

function closedVolume(record?:PlanHistory) {
  const orders=record?.orders.filter(o=>o.kind==="closed");
  if(!orders?.length || record?.order_count!==record?.orders.length ||
    new Set(orders.map(o=>o.id)).size!==orders.length) return "平仓量待核实";
  let total=0n;
  for(const order of orders) {
    const lots=decimalUnits(order.lots??"",10);
    if(!lots)return "平仓量待核实";
    total+=lots;
  }
  return "平仓 "+fixedUnits(total,10).replace(/(\.\d{2}\d*?)0+$/, "$1")+" 手 · "+orders.length+" 笔";
}

export default function TradingPlanList({
  plans,account,stale=false,refresh,online=true,
  counts,
  cursors,
  attentionPlanIds = new Set<string>(),
  countReady = true,
  open,
}: {
  plans: Plan[]; refresh?:number; online?:boolean; account?:import("./trading").Account;stale?:boolean;
  cursors?: Record<string, string | null>;
  counts?: Record<"processing" | "watching" | "ended", number>;
  attentionPlanIds?: Set<string>;
  countReady?: boolean;
  open(plan: Plan): void;
}) {
  const [filter,setFilter]=useState("");
  const rows = plans.map((plan) => {
    const view = planPresentation(plan);
    return {
      plan,
      ...view,
      ...(!plan.workflow && view.key !== "unknown" && attentionPlanIds.has(plan.id)
        ? {
            key: "positionConflict" as const,
            group: "attention" as const,
            tone: "review" as const,
            label: "待核对",
            detail: "核对券商订单和保护",
          }
        : {}),
    };
  });
  const historyAccount=account?.watch_v1 && rows.some(r=>r.group==="ended"&&r.key==="closed") ? account.id : "";
  const historyKey=JSON.stringify([historyAccount,rows.filter(r=>r.group==="ended").map(r=>r.plan.id)]);
  const [history,setHistory]=useState<{key:string;items:PlanHistory[]}>();
  useEffect(()=>{
    if(!historyAccount||!online)return;
    const controller=new AbortController();
    const params=new URLSearchParams({account_id:historyAccount,cursor:"0",limit:"100"});
    void api<{items:PlanHistory[]}>("/trading/history/plans?"+params,undefined,controller.signal)
      .then(page=>{
        if(!controller.signal.aborted)setHistory({key:historyKey,items:page.items});
      }).catch(()=>{
        if(!controller.signal.aborted)logTradingReadFailure("计划复盘","已结束计划净盈亏待核实");
      });
    return ()=>controller.abort();
  },[historyAccount,historyKey,refresh,online]);
  const invalid = rows.some(
    (row) => row.plan.workflow && !["processing", "watching", "ended"].includes(row.plan.workflow.group),
  );
  const unresolved = rows.some(
    (row) => row.key === "reconcile" && row.plan.workflow && row.plan.workflow.phase !== "reconcile",
  );
  useEffect(() => {
    if (invalid || unresolved) logTradingReadFailure("计划状态", "发现未识别的计划分组或阶段，已标记待核对");
  }, [invalid, unresolved]);
  const zoneGroup=rows.some(r=>r.group==="watch")?"watch":rows.some(r=>r.group==="attention")?"attention":"ended";
  function section(group: string, title: string) {
    const items = rows.filter((row) => row.group === group);
    const ordered = items.every((row) => !!row.plan.workflow);
    if (!items.length) return null;
    const priority = (tone: string) => (tone === "unknown" ? -1 : tone === "review" ? 0 : tone === "blocked" ? 1 : 2);
    const endedAt = (row: (typeof items)[number]) =>
      row.plan.workflow?.ended_at ?? Math.max(0, ...(row.plan.timeline || []).map((event) => event.observed_at || 0));
    const content = (
      ordered
        ? items
        : items.sort((a, b) => (group === "ended" ? endedAt(b) - endedAt(a) : priority(a.tone) - priority(b.tone)))
    ).filter(row=>group!=="watch"||!filter||row.plan.workflow?.watch_orders?.some(o=>o.status===filter)).map((row) => {
      const p = row.plan;
      const spec = row.tone === "draft" ? p.spec : p.approved_spec || p.spec;
      const step = spec.steps.find((s) => s.intent.action === "open") || spec.steps[0];
      const side = step?.intent.order_type?.split("_")[0];
      const frame = step?.condition?.capture?.timeframe ?? step?.condition?.signal?.timeframe;
      const compact=account?.watch_v1 && ["fixed_stop","managed","pending"].includes(row.key) && group==="watch" && !!p.workflow?.watch_orders?.length &&
        !p.workflow.position_conflict && !p.workflow.reconnecting;
      const issue=account?.watch_v1 && group!=="ended" && (group==="watch" || p.workflow?.running || p.workflow?.watch_orders?.length)
        ? watchIssue(account,p,stale) : "";
      const warning=compact && account && workerDelayed(account) ? "巡检待核实" : "";
      const outdated=compact && !watchCurrent(p,stale);
      const closed=account?.watch_v1 && group==="ended" && row.key==="closed";
      const record=closed && history?.key===historyKey ? history.items?.find(item=>item.plan_id===p.id) : undefined;
      const validRecord=record && !record.voided && record.orders?.every(o=>o.account_id===account?.id) ? record : undefined;
      const net=validRecord?.net_complete ? validRecord.net : null;
      const dated=account?.watch_v1 && (group==="watch"||group==="ended");
      const revision = versionNote(p);
      const progress=p.entry_progress??p.workflow?.touch_progress;
      return (
        <Button variant="ghost" key={p.id} className="trading-plan-row" data-watch-row={dated} onClick={() => open(p)}>
          <span className="plan-line">
            <span className="plan-instrument">
              <strong>{step?.intent.symbol || p.spec.title}</strong>
              {side === "buy" && <b className="trade-gain">↗ 多</b>}
              {side === "sell" && <b className="trade-loss">↘ 空</b>}
              {frame&&<span>{frame}</span>}
            </span>
            {outdated||warning?<span className="plan-status" data-tone="blocked">{outdated?"快照待核实":warning}</span>:<StatusMark code={row.key} />}
          </span>
          {issue&&<span className="watch-issue">{issue}</span>}
          {closed&&<span className="plan-line watch-result">
            <span>{closedVolume(validRecord)}</span>
            {net!=null?<b className={Number(net)<0?"trade-loss":Number(net)>0?"trade-gain":""}>{Number(net)>0?"+":""}{money(net)}</b>:<span>净盈亏待核实</span>}
          </span>}
          {!closed&&!compact&&<span className="plan-line plan-detail">
            <span>{row.detail}</span>
            {row.at && !dated ? <time>{displayTime(row.at, true)}</time> : row.risk && <span>风险上限 ${row.risk}</span>}
          </span>}
          {account?.watch_v1&&<WatchCard account={account} plan={p} stale={stale} compact={compact}/>}
          {p.workflow?.minute_backlog && <span className="plan-supplement">{minuteWarning(p.workflow)}</span>}
          {progress&&!(account?.watch_v1&&group==="ended")&&(!compact||Number(progress.unsent)>0||Number(progress.rejected)>0||Number(progress.unknown)>0||Number(p.workflow?.in_flight_lots)>0)&&<span className="plan-supplement">{p.workflow?.reconnecting||p.workflow?.freshness==="stale"?"上次核实 · ":""}已成 {price(progress.filled)} 手 · 已挂 {price(progress.pending)} 手 · 未派发 {price(progress.unsent)} 手</span>}
          {revision && <span>{revision}</span>}
          {((!closed&&!compact&&row.volume) || row.note) && (
            <span className="plan-supplement">{[!compact&&row.volume, row.note].filter(Boolean).join(" · ")}</span>
          )}
          {dated&&<span className="watch-dates">
            <PlanTime at={p.workflow?.created_at} label="创建时间"/>
            {group==="ended"&&<PlanTime at={row.at} label="结束时间"/>}
          </span>}
          <span className="sr-only">{p.spec.title}</span>
        </Button>
      );
    });
    const scope = group === "watch" ? "watching" : group === "attention" ? "processing" : "ended";
    return (
      <section data-trading-group={group} className="plan-group">
        <h3>
          {title} <small>{invalid ? "待确认" : (counts?.[scope] ?? (countReady ? items.length : "…"))}</small>
          {account?.watch_v1&&(group!=="attention"||zoneGroup===group)&&<span className="watch-unit">
            {[group==="watch"?"净浮盈亏":group==="ended"?"已实现净盈亏":null,
              group!=="attention"&&account.identity.currency,zoneGroup===group&&displayOffset()].filter(Boolean).join(" · ")}
          </span>}
        </h3>
        {account?.watch_v1&&group==="watch"&&<div className="watch-filters">
          {["","position","pending"].map((v,i)=><Button key={v} aria-label={["全部","持仓","挂单"][i]} variant="ghost" aria-pressed={filter===v} onClick={()=>setFilter(v)}>{["全部","持仓","挂单"][i]} {items.filter(r=>!v||r.plan.workflow?.watch_orders?.some(o=>o.status===v)).length}</Button>)}
          {cursors?.watching&&<small>筛选已加载计划</small>}
          {!content.length&&<small>当前没有匹配计划</small>}</div>}
        {content}
        {cursors?.[scope] && <div data-plan-page={scope} aria-hidden="true" />}
      </section>
    );
  }
  return (
    <div className="plan-list">
      {section("attention", "需要处理")}
      {section("watch", "正在值守")}
      {section("ended", "已结束")}
    </div>
  );
}
