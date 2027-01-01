import { useTradingEnvironment } from "./environment";
import { useEffect, useRef, useState } from "react";
import { logEvent } from "../logs";
import {planPresentation} from "./planPresentation";
import { ShieldCheck } from "lucide-react";
import { displayTime } from "../displayTime";
import { decimalPlaces, money, price } from "./format";
import { fresh, distanceSize, distanceUnit } from "./directOpenSizing";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import { watchTotals } from "./watchMath";
import type { Account, Plan } from "./trading";
import "./watch-card.css";

function recent(at?:number|null,ttl=15000,now=Date.now()) {
  return !!at && now>=at && now-at<ttl;
}
function elapsed(at:number,now:number){
  const seconds=Math.floor((now-at)/1000);
  return seconds>=0&&seconds<60?seconds+" 秒前":displayTime(at,true);
}
export function notificationStatus(account:Account) {
  const h=account.watch_health;
  return h?.notifications==="delivery_error"?"最近投递失败":h?.notifications==="phone_topic_missing"?"未配置":h?.notifications==="phone_delivery_disabled"?"已关闭":
    h?.notifications==="configured"&&recent(h.checked_at,90000)?"已配置 · 设备实收待核实":"投递状态待核实";
}
function watchIssue(account:Account, plan:Plan, stale:boolean,now:number) {
  const snapshot=account.snapshot;
  const symbols=new Set(plan.approved_spec?.steps.map(step=>step.intent.symbol) ?? []);
  const issues:string[]=[];
  if(plan.workflow?.interruption) issues.push("值守受阻");
  for(const symbol of symbols) {
    const session=account.watch_health?.market?.states[symbol];
    if(session?.until && session.until<=now) continue;
    if(session?.phase==="halted") issues.push(symbol+" · 券商限制待核对");
    else if(!stale && snapshot.ea_online && snapshot.broker_online && recent(snapshot.captured_at,15000,now) &&
      (session?.phase==="open" || session?.phase==="expected") && !fresh(snapshot.quotes?.[symbol],now))
      issues.push(symbol+" · 行情异常");
  }
  return issues.join(" · ");
}

// Only diagnostic logging has a grace period. Verification and trading keep their own deadlines.
function useLateUpdate(at:number|undefined) {
  const { now: businessNow } = useTradingEnvironment();
  const [,refresh]=useState(0);
  const deadline=at && at+25_000;
  useEffect(()=>{
    if(!deadline)return;
    const timer=setTimeout(()=>refresh(n=>n+1),Math.max(0,deadline-businessNow()));
    return ()=>clearTimeout(timer);
  },[deadline]);
  return !!deadline && businessNow()>=deadline;
}

export function PlanDiagnostics({account,online,stale}:{account:Account;online:boolean;stale:boolean}) {
  const {now}=useTradingEnvironment();
  const s=account.snapshot;
  const worker=account.watch_health?.worker;
  const watching=account.plans.filter(p=>p.workflow?.group==="watching" && p.workflow.watch_orders?.length);
  const snapshotAt=Math.min(s.captured_at??0,account.observed_at??0,
    ...watching.map(p=>p.workflow?.watch_verified_at??0));
  const lateSnapshot=useLateUpdate(snapshotAt);
  const lateWorker=useLateUpdate(worker??undefined);
  const issues:string[]=[];
  if(!s.ea_online || !s.broker_online) issues.push("桥接离线");
  else if(!s.complete) issues.push("订单快照不完整");
  else if(watching.some(p=>p.workflow?.watch_reliable===false && p.workflow.freshness==="fresh" && !p.workflow.position_conflict))
    issues.push("订单快照待核对");
  else if(watching.length && (!snapshotAt || lateSnapshot)) issues.push("快照更新延迟");
  if(!worker || lateWorker) issues.push("执行进程待核实");
  if(account.watch_health?.notifications==="delivery_error") issues.push("执行通知投递失败");
  for (const plan of account.plans) {
    const w = plan.workflow;
    if (w?.group === "ended" || !(w?.group === "watching" || w?.running || w?.watch_orders?.length)) continue;
    const issue = watchIssue(account, plan, stale,now());
    if (issue) issues.push(issue);
  }
  const message = !online ? "手机离线" : account.watch_v1 ? [...new Set(issues)].sort().join(" · ") : "";
  const previous = useRef(new Map<string,string>());
  useEffect(() => {
    const last = previous.current.get(account.id) || "";
    if (last === message || (!message && stale)) return;
    previous.current.set(account.id, message);
    logEvent({
      module:"交易", action:"计划页状态", object:account.identity.environment+" · "+account.id.slice(-6),
      message:message || "计划页异常已解除", level:message ? "warning" : "info",
      result:message ? "failure" : "recovery",
    });
  }, [account.id, account.identity.environment, message, stale]);
  return null;
}

function watchCurrent(plan:Plan,stale:boolean,now:number) {
  const w=plan.workflow;
  return !stale && !!w?.watch_reliable && !w.position_conflict && recent(w.watch_verified_at,15000,now) && !w.reconnecting && w.freshness!=="stale";
}

export function WatchCard({account,plan,stale,detail=false,hero=false,compact=false}:{compact?:boolean;account:Account;plan:Plan;stale:boolean;detail?:boolean;hero?:boolean}) {
  const { now: businessNow } = useTradingEnvironment();
  const w=plan.workflow;
  if(!w?.watch_orders?.length||w.group==="ended")return null;
  const live=watchCurrent(plan,stale,businessNow());
  return <span className="oms-ticket-card" data-hero={hero}>
    {["position","pending"].map(status=>{
      const rows=w.watch_orders!.filter(o=>o.status===status);
      if(!rows.length)return null;
      const symbol=rows[0].symbol, position=status==="position";
      const tick=account.snapshot.instruments?.find(i=>i.symbol===symbol)?.tick_size;
      const total=tick&&watchTotals(rows,decimalPlaces(tick));
      const pnl=summarizePnl(rows);
      const amount=pnl.missing?null:pnlDecimal(pnl.total);
      const quote=account.snapshot.quotes?.[symbol];
      const missing=rows.filter(o=>!(Number(o.sl)>0));
      return <span className="oms-ticket-block" key={status}>
        {!!missing.length&&<strong className="trade-loss">缺止损 {missing.length}/{rows.length} 票 · {total&&total.sl.missing} 手 · {missing.map(o=>"#"+o.ticket).join(" ")}</strong>}
        {!total||w.position_conflict?<span>归属、手数或保护待核对</span>:<>
          {hero&&<span className="watch-focus">

            <strong>{!live?"当前待核实":missing.length?"止损未全覆盖":new Set(rows.map(o=>Number(o.sl))).size>1?"止损均价 "+total.sl.value:"止损 "+total.sl.value}</strong>
            <span>{planPresentation(plan).detail}</span>
          </span>}
          <span className="plan-line"><span>{position?"持仓":"已挂"} {total.lots} 手 · {rows.length} 笔</span>
            {position&&<b className={amount==null?"":Number(amount)<0?"trade-loss":"trade-gain"}>{amount==null?"费用待核实":<>{Number(amount)>0?"+":""}{money(amount)}<span className={detail?"":"sr-only"}> {account.identity.currency}</span></>}</b>}</span>
          {detail&&<span className="watch-prices"><span>{position?"入场":"挂单"}均价<b>{total.entry.value}</b></span>
            <span>止损均价<b>{missing.length?"未全覆盖":total.sl.value}</b></span>
            <span>止盈均价<b>{total.tp.value}</b></span></span>}
          {(detail||missing.length>0||total.tp.count>0&&total.tp.count<rows.length)&&<span className="watch-proof"><ShieldCheck size={15}/>{live?"券商已核实":"上次快照"} · 止损 {total.sl.count}/{rows.length} 笔{total.tp.count>0&&total.tp.count<rows.length?" · 止盈覆盖 "+total.tp.covered+" / "+total.lots+" 手":""}</span>}
        </>}
        {detail&&!position&&w.touch_update?.target?.price&&<span>趋势线目标 {w.touch_update.target.price} · 以实挂为准</span>}
        {detail&&!hero&&!position&&rows.map(o=>{
          const buy=o.order_type==="buy_stop";
          const delta=(buy?Number(o.open_price)-Number(quote?.ask):Number(quote?.bid)-Number(o.open_price))/distanceSize(symbol);
          return <span key={o.ticket}>#{o.ticket} · {price(o.lots)} 手 @ {price(o.open_price)}
            {!position&&o.order_type.endsWith("_stop")&&live&&fresh(quote,businessNow())&&Number.isFinite(delta)&&
              (delta<=0?" · 到价，回执待核对":" · 距 "+(buy?"Ask ":"Bid ")+delta.toFixed(1)+" "+distanceUnit(symbol))}</span>;
        })}
      </span>;
    })}
    {(detail||(!compact&&!live))&&<span className="watch-time">{live?"核实":"上次快照 · 当前待核实"} {w.watch_verified_at?elapsed(w.watch_verified_at,businessNow()):"—"}</span>}
  </span>;
}
