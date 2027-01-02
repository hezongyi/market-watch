import { useTradingEnvironment } from "./environment";
import {useTradingSnapshot} from "./tradingSnapshots";
import {historyLabel} from "./planStatus";
import {useEffect, useRef, useState} from "react";
import type { ReplayPosition } from "./PlanReplay";
import { ChevronRight, Layers, LoaderCircle } from "lucide-react";
import {Button} from "../components/ui/button";
import {errorMessage} from "../../api";
import {brokerDay, money} from "./format";
import {historyQuery, type HistoryFilters} from "./ArchiveFilters";

import type {Account} from "./trading";
import "./plan-history.css";

export type LinkedOrder = {position_id?:string;group_id?:string;open_price?:string;tax?:string|null;id:string; account_id:string; kind:string; sources:string[]; ticket:string; symbol:string; side?:string; lots?:string; opened?:string; ended?:string;
  profit?:string|null; reported_profit?:string|null; net?:string|null; net_complete?:boolean; commission?:string|null; swap?:string|null; close_price?:string|null};
export type PlanHistory = {positions?:ReplayPosition[];relation?:string;plan_id:string; state:string; title:string; started:string|null; ended:string|null; archived_at?:string|null; last_close_at?:string|null; symbol:string|null;
  order_count:number; net:string|null; net_complete:boolean; outcome?:string; outcome_code?:string; withdrawal_reason?:string|null; voided?:boolean; traded?:boolean; orders:LinkedOrder[]};
type Result = {net?:string|null;net_complete?:boolean;realized_count?:number;items:PlanHistory[]; next_cursor:number|null; time_basis:string; summary_scope:string;
  coverage:{closed_orders:number;linked_orders:number;unlinked_orders:number;ambiguous_orders:number;plans_with_linked_orders:number}};

function dateLabel(value?:string|null) {
  if (!value) return "时间待核对";
  const match=/^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?/.exec(value);
  return match ? `${brokerDay(match[1])}${match[2]?` ${match[2]}`:""}` : "时间待核对";
}

export default function PlanHistoryPanel({surface,account,filters,active,online,refresh,openPlan}:{surface:React.RefObject<HTMLDivElement|null>;account:Account;filters:HistoryFilters;active:boolean;online:boolean;refresh:number;openPlan(id:string, record?:PlanHistory):void}) {
  const { api } = useTradingEnvironment();
  const [loadedResult,setResult]=useState<Result>();
  const [loading,setLoading]=useState(false),[error,setError]=useState("");
  const [cursor,setCursor]=useState(0),[retry,setRetry]=useState(0);
  const completed=useRef("");
  const previousRefresh=useRef(refresh);
  const dateQuery=historyQuery({...filters,group:"closed"});
  dateQuery.delete("group");
  const serial=new URLSearchParams(dateQuery); serial.set("account_id",account.id);
  const [includeVoided,setIncludeVoided]=useState(false);
  const [outcome,setOutcome]=useState("");
  if(outcome)serial.set("outcome",outcome);
  if(includeVoided) serial.set("include_voided","true");
  const scope=serial.toString();
  const resource="/trading/history/plans?"+scope;
  const {value:cached,store}=useTradingSnapshot<Result>(resource);
  const sentinel=useRef<HTMLDivElement>(null);
  const lastScope=useRef(scope);
  useEffect(()=>{
    if(lastScope.current!==scope){
      lastScope.current=scope;completed.current="";
      setResult(undefined);setCursor(0);setError("");
      if(cursor!==0)return;
    }
    if(!active||!online)return;
    if(previousRefresh.current!==refresh){
      previousRefresh.current=refresh;
      if(cursor!==0){setCursor(0);return;}
    }
    const key=JSON.stringify([scope,refresh,cursor,retry]);
    if(completed.current===key)return;
    const requestCursor=cursor;
    const controller=new AbortController();setLoading(true);setError("");
    const params=new URLSearchParams(serial);params.set("cursor",String(requestCursor));
    void store!.request("/trading/history/plans?"+params,signal=>api<Result>("/trading/history/plans?"+params,undefined,signal)).then(page=>{
      if(controller.signal.aborted)return;
      if(page.next_cursor!=null && page.next_cursor<=requestCursor) throw new Error("分页位置未更新，请重试");
      if(!requestCursor)store!.put(resource,page);
      completed.current=key;
      setResult(old=>{
        const byId=new Map((requestCursor?old?.items:[])?.map(item=>[item.plan_id,item]));
        for(const item of page.items)byId.set(item.plan_id,item);
        return {...page,items:Array.from(byId.values())};
      });
    }).catch(e=>{if(!controller.signal.aborted)setError(errorMessage(e));})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return()=>{controller.abort();setLoading(false);};
  },[active,online,refresh,account.id,scope,cursor,retry]);
  const result=(lastScope.current===scope?loadedResult:undefined)??cached;
  const next=loadedResult?.next_cursor;
  useEffect(()=>{
    const root=surface.current, target=sentinel.current;
    if(!active || !online || loading || error || next==null || next<=cursor || !target || !root)return;
    const observer=new IntersectionObserver(entries=>{
      if(entries.some(entry=>entry.isIntersecting))setCursor(next);
    },{root,rootMargin:"0px 0px 180px 0px"});
    observer.observe(target);
    return ()=>observer.disconnect();
  },[active,online,loading,error,next,cursor,surface]);
  const coverage=result?.coverage;
  return <section className="plan-history-panel" aria-label="按计划查看历史">
    <select className="rounded-lg bg-transparent px-2 py-1 text-sm" aria-label="计划结局" value={outcome} onChange={e=>setOutcome(e.target.value)}>
      <option value="">全部结局</option><option value="closed">已平仓</option>
      <option value="unfilled">未成交</option><option value="cancelled">取消或停止</option>
      <option value="rejected">券商拒绝</option><option value="transferred">已转交</option>
      <option value="released">已解除托管</option><option value="voided">已作废</option>
    </select>
    {!outcome&&<Button variant="ghost" size="sm" aria-pressed={includeVoided} onClick={()=>setIncludeVoided(!includeVoided)}>{includeVoided?"隐藏已作废":"包含已作废"}</Button>}
    {coverage&&<>
      <div className="archive-realized" role="status">
        <span><b>已关联净盈亏</b><small>{coverage.plans_with_linked_orders} 个计划 · {coverage.linked_orders} 笔</small></span>
        <strong className="history-net" data-sign={result?.net_complete&&result.net?Math.sign(Number(result.net)):0}>
          {result?.net_complete&&result.net?(Number(result.net)>0?"+":"")+money(result.net):"净额待核对"}
        </strong>
      </div>
      {(coverage.unlinked_orders>0||coverage.ambiguous_orders>0)&&<small className="plan-history-note">
        {[coverage.unlinked_orders>0 && coverage.unlinked_orders+" 笔未关联",coverage.ambiguous_orders>0 && coverage.ambiguous_orders+" 笔归属不明确"].filter(Boolean).join(" · ")}，未计入计划净额。
      </small>}
    </>}
    {!online&&!result?.items.length&&<p className="trading-empty">离线时暂无计划历史，联网后自动加载。</p>}
    {online&&error&&<div className="plan-history-error" role="alert">{error}<Button variant="outline" onClick={()=>setRetry(value=>value+1)}>重试</Button></div>}
    {online&&!loading&&!error&&result&&!result.items.length&&<p className="trading-empty">当前筛选条件下没有能可靠关联到计划的历史订单。</p>}
    {result?.items.map(plan=><article className="plan-history-card" key={plan.plan_id}>
      <button className="plan-history-open" onClick={()=>openPlan(plan.plan_id, plan)}>
        <Layers size={18} aria-hidden="true"/>
        <span><b>{plan.symbol||"多品种"} · {plan.title||"交易计划"}</b>
          <small>{historyLabel(plan) || (plan.order_count ? `${plan.order_count} 次退出` : "已结束") } · {plan.ended ? dateLabel(plan.ended) : plan.last_close_at ? `最近平仓 ${dateLabel(plan.last_close_at)}` : plan.archived_at ? `归档 ${dateLabel(plan.archived_at)}` : "结束时间未知"}{plan.relation==="managed"?" · 参与管理":""}</small></span>
        <strong className="history-net" data-sign={plan.net_complete&&plan.net?Math.sign(Number(plan.net)):0}>
          {plan.traded === false ? "无成交" : plan.net_complete&&plan.net?(Number(plan.net)>0?"+":"")+money(plan.net):"净额待核对"}
        </strong><ChevronRight size={16} aria-hidden="true"/>
      </button>
    </article>)}
    {loading&&!result?.items.length&&<div className="plan-history-loading"><LoaderCircle aria-label="正在读取计划历史"/></div>}
    {!!result?.items.length && result.next_cursor==null && <small className="history-end">已显示全部记录</small>}
    {next!=null && <div ref={sentinel} aria-hidden="true" style={{height:1}}/>}
  </section>;
}
