import {useEffect, useRef, useState} from "react";
import PlanReplay, { type ReplayPosition } from "./PlanReplay";
import { ChevronRight, Layers, LoaderCircle } from "lucide-react";
import {Button} from "../components/ui/button";
import MobileSheet from "../MobileSheet";
import {api, errorMessage} from "../../api";
import {money} from "./format";
import {historyQuery, type HistoryFilters} from "./ArchiveFilters";
import {ArchiveFacts, type ArchivedTrade} from "./ArchivePanel";
import type {Account} from "./trading";
import "./plan-history.css";

export type LinkedOrder = {position_id?:string;group_id?:string;open_price?:string;tax?:string|null;id:string; account_id:string; kind:string; sources:string[]; ticket:string; symbol:string; side?:string; lots?:string; opened?:string; ended?:string;
  profit?:string|null; reported_profit?:string|null; net?:string|null; net_complete?:boolean; commission?:string|null; swap?:string|null; close_price?:string|null};
export type PlanHistory = {positions?:ReplayPosition[];relation?:string;plan_id:string; state:string; title:string; started:string|null; ended:string|null; symbol:string|null;
  order_count:number; net:string|null; net_complete:boolean; orders:LinkedOrder[]};
type Result = {net?:string|null;net_complete?:boolean;realized_count?:number;items:PlanHistory[]; next_cursor:number|null; time_basis:string; summary_scope:string;
  coverage:{closed_orders:number;linked_orders:number;unlinked_orders:number;ambiguous_orders:number;plans_with_linked_orders:number}};

function dateLabel(value?:string|null) {
  if (!value) return "时间待核对";
  const match=/^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?/.exec(value);
  return match ? `${match[1]}${match[2]?` ${match[2]}`:""}` : "时间待核对";
}

export default function PlanHistoryPanel({account,filters,active,online,refresh,openPlan,openChart}:{openChart(t:ArchivedTrade):void;account:Account;filters:HistoryFilters;active:boolean;online:boolean;refresh:number;openPlan(id:string):void}) {
  const [result,setResult]=useState<Result>();
  const [loading,setLoading]=useState(false),[error,setError]=useState("");
  const [cursor,setCursor]=useState(0),[retry,setRetry]=useState(0);
  const previousRefresh=useRef(refresh);
  const [replay,setReplay]=useState<PlanHistory>();
  const [detail,setDetail]=useState<ArchivedTrade>();
  const [detailError,setDetailError]=useState("");
  useEffect(()=>{if(!active){setDetail(undefined);setReplay(undefined);}},[active]);
  const dateQuery=historyQuery({...filters,group:"closed"});
  const serial=new URLSearchParams(dateQuery); serial.set("account_id",account.id);
  useEffect(()=>{setResult(undefined);setReplay(undefined);setDetail(undefined);setCursor(0);setError("");},[serial.toString()]);
  useEffect(()=>{
    if(!active||!online)return;
    if(previousRefresh.current!==refresh){
      previousRefresh.current=refresh;
      if(cursor!==0){setCursor(0);return;}
    }
    const requestCursor=cursor;
    const controller=new AbortController();setLoading(true);setError("");
    const params=new URLSearchParams(serial);params.set("cursor",String(requestCursor));
    void api<Result>("/trading/history/plans?"+params,undefined,controller.signal).then(page=>{
      if(controller.signal.aborted)return;
      setResult(old=>{
        if(!requestCursor)return page;
        const prior=old?.items||[],ids=new Set(prior.map(item=>item.plan_id));
        return {...page,items:[...prior,...page.items.filter(item=>!ids.has(item.plan_id))]};
      });
    }).catch(e=>{if(!controller.signal.aborted)setError(errorMessage(e));})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return()=>{controller.abort();setLoading(false);};
  },[active,online,refresh,account.id,serial.toString(),cursor,retry]);
  const coverage=result?.coverage;
  useEffect(()=>{
    if(!detail||!active||!online||detail.account_id!==account.id)return;
    const controller=new AbortController();setDetailError("");
    void api<ArchivedTrade>("/trading/archive/detail?"+new URLSearchParams({account_id:account.id,id:detail.id}),undefined,controller.signal)
      .then(value=>{if(!controller.signal.aborted)setDetail(value);})
      .catch(e=>{if(!controller.signal.aborted)setDetailError(errorMessage(e));});
    return()=>controller.abort();
  },[account.id,detail?.id,active,online]);
  return <section className="plan-history-panel" aria-label="按计划查看历史">
    {coverage&&<div className="plan-history-coverage" role="status">
      <header><strong>已关联净盈亏 · {account.identity.currency}</strong>
        <strong className="history-net" data-sign={result?.net_complete&&result.net?Math.sign(Number(result.net)):0}>
          {result?.net_complete&&result.net?(Number(result.net)>0?"+":"")+money(result.net):"净额待核对"}
        </strong></header>
      <span>{coverage.linked_orders}/{coverage.closed_orders} 笔历史订单已关联</span>
      {(coverage.unlinked_orders>0||coverage.ambiguous_orders>0)&&<small>
        {coverage.unlinked_orders>0&&`${coverage.unlinked_orders} 笔未关联`}
        {coverage.unlinked_orders>0&&coverage.ambiguous_orders>0&&" · "}
        {coverage.ambiguous_orders>0&&`${coverage.ambiguous_orders} 笔归属不明确，未计入计划`}
      </small>}
      <small>按平仓明细去重。转交后的同一笔交易可出现在多个计划中。</small>
    </div>}
    {error&&<div className="plan-history-error" role="alert">{error}<Button variant="outline" onClick={()=>setRetry(value=>value+1)}>重试</Button></div>}
    {!loading&&!error&&!result?.items.length&&<p className="trading-empty">当前筛选条件下没有能可靠关联到计划的历史订单。</p>}
    {result?.items.map(plan=><article className="plan-history-card" key={plan.plan_id}>
      <button className="plan-history-open" onClick={()=>setReplay(plan)}>
        <Layers size={18} aria-hidden="true"/>
        <span><b>{plan.symbol||"多品种"} · {plan.title||"交易计划"}</b>
          <small>{plan.order_count} 次退出 · {dateLabel(plan.ended)}{plan.relation==="managed"?" · 参与管理":""}</small></span>
        <strong className="history-net" data-sign={plan.net_complete&&plan.net?Math.sign(Number(plan.net)):0}>
          {plan.net_complete&&plan.net?(Number(plan.net)>0?"+":"")+money(plan.net):"净额待核对"}
        </strong><ChevronRight size={16} aria-hidden="true"/>
      </button>
    </article>)}
    <MobileSheet title={replay?.title||"计划复盘"} description={(replay?.symbol??"多品种")+" · 按计划复盘"}
      open={!!replay} close={()=>setReplay(undefined)}>
      {replay&&<PlanReplay plan={replay} currency={account.identity.currency}
        select={o=>setDetail({...o,close_price:o.close_price??undefined,profit:o.profit??undefined,net:o.net??undefined,
          commission:o.commission??undefined,swap:o.swap??undefined,tax:o.tax??undefined})}
        openPlan={id=>{setReplay(undefined);openPlan(id);}}/>}
    </MobileSheet>
    <MobileSheet title="计划关联订单详情" open={!!detail} close={()=>setDetail(undefined)}>
      {detail&&<><ArchiveFacts order={detail}/>
        {detail.chart?.reason?<p>{detail.chart.reason}</p>:<Button disabled={!online||!detail.chart?.symbol||!detail.open_price||!detail.close_price}
          onClick={()=>{setDetail(undefined);setReplay(undefined);openChart(detail);}}>查看成交图表</Button>}{detailError&&<p className="mobile-inline-error" role="alert">{detailError}</p>}</>}
    </MobileSheet>
    {loading&&<div className="plan-history-loading"><LoaderCircle aria-label="正在读取计划历史"/></div>}
    {result?.next_cursor!=null&&!loading&&<Button variant="outline" onClick={()=>setCursor(result.next_cursor!)}>更多计划历史</Button>}
  </section>;
}
