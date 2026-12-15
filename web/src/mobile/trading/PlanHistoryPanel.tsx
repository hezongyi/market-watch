import {useEffect, useRef, useState} from "react";
import {LoaderCircle} from "lucide-react";
import {Button} from "../components/ui/button";
import MobileSheet from "../MobileSheet";
import {api, errorMessage} from "../../api";
import {money} from "./format";
import {historyQuery, type HistoryFilters} from "./ArchiveFilters";
import {ArchiveFacts, type ArchivedTrade} from "./ArchivePanel";
import type {Account} from "./trading";
import "./plan-history.css";

type LinkedOrder = {id:string; account_id:string; kind:string; sources:string[]; ticket:string; symbol:string; side?:string; lots?:string; opened?:string; ended?:string;
  profit?:string|null; reported_profit?:string|null; net?:string|null; net_complete?:boolean; commission?:string|null; swap?:string|null; close_price?:string|null};
type PlanHistory = {plan_id:string; state:string; title:string; started:string|null; ended:string|null; symbol:string|null;
  order_count:number; net:string|null; net_complete:boolean; orders:LinkedOrder[]};
type Result = {items:PlanHistory[]; next_cursor:number|null; time_basis:string; summary_scope:string;
  coverage:{closed_orders:number;linked_orders:number;unlinked_orders:number;ambiguous_orders:number;plans_with_linked_orders:number}};

function dateLabel(value?:string|null) {
  if (!value) return "时间待核对";
  const match=/^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?/.exec(value);
  return match ? `${match[1]}${match[2]?` ${match[2]}`:""}` : "时间待核对";
}

export default function PlanHistoryPanel({account,filters,active,online,refresh,openPlan}:{account:Account;filters:HistoryFilters;active:boolean;online:boolean;refresh:number;openPlan(id:string):void}) {
  const [result,setResult]=useState<Result>();
  const [loading,setLoading]=useState(false),[error,setError]=useState("");
  const [cursor,setCursor]=useState(0),[retry,setRetry]=useState(0);
  const previousRefresh=useRef(refresh);
  const [detail,setDetail]=useState<ArchivedTrade>();
  const [detailError,setDetailError]=useState("");
  useEffect(()=>{if(!active)setDetail(undefined);},[active]);
  const dateQuery=historyQuery({...filters,group:"closed"});
  const serial=new URLSearchParams(dateQuery); serial.set("account_id",account.id);
  useEffect(()=>{setResult(undefined);setCursor(0);setError("");},[serial.toString()]);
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
    if(!detail||!active)return;
    const controller=new AbortController();setDetailError("");
    void api<ArchivedTrade>("/trading/archive/detail?"+new URLSearchParams({account_id:account.id,id:detail.id}),undefined,controller.signal)
      .then(value=>{if(!controller.signal.aborted)setDetail(value);})
      .catch(e=>{if(!controller.signal.aborted)setDetailError(errorMessage(e));});
    return()=>controller.abort();
  },[account.id,detail?.id,active]);
  return <section className="plan-history-panel" aria-label="按计划查看历史">
    {coverage&&<div className="plan-history-coverage" role="status">
      <strong>计划关联情况</strong>
      <span>{coverage.linked_orders}/{coverage.closed_orders} 笔历史订单已关联</span>
      {(coverage.unlinked_orders>0||coverage.ambiguous_orders>0)&&<small>
        {coverage.unlinked_orders>0&&`${coverage.unlinked_orders} 笔未关联`}
        {coverage.unlinked_orders>0&&coverage.ambiguous_orders>0&&" · "}
        {coverage.ambiguous_orders>0&&`${coverage.ambiguous_orders} 笔归属不明确，未计入计划`}
      </small>}
      <small>计划金额仅合计已关联订单，费用资料不完整时不显示净额。</small>
    </div>}
    {error&&<div className="plan-history-error" role="alert">{error}<Button variant="outline" onClick={()=>setRetry(value=>value+1)}>重试</Button></div>}
    {!loading&&!error&&!result?.items.length&&<p className="trading-empty">当前筛选条件下没有能可靠关联到计划的历史订单。</p>}
    {result?.items.map(plan=><article className="plan-history-card" key={plan.plan_id}>
      <header><div><strong>{plan.symbol||"多品种计划"} · {plan.title||"交易计划"}</strong>
        <small>{dateLabel(plan.started)} 至 {dateLabel(plan.ended)}</small></div>
        <span>{plan.net_complete?money(plan.net??undefined):"净额待核对"}</span></header>
      <div className="plan-history-card-meta"><span>{plan.order_count} 笔已关联订单</span><span>{plan.state}</span></div>
      <ul>{plan.orders.map(order=><li key={order.id}>
        <button className="plan-history-order" onClick={()=>setDetail({...order,close_price:order.close_price??undefined,profit:order.profit??undefined,net:order.net??undefined,commission:order.commission??undefined,swap:order.swap??undefined})}>
          <span><b>{order.symbol} · #{order.ticket}</b><small>{order.side||"券商订单"}　{dateLabel(order.ended||order.opened)}</small></span>
          <strong>{order.net_complete&&order.net!=null?money(order.net):order.reported_profit!=null?`来源盈亏 ${money(order.reported_profit)}`:"净额待核对"}</strong>
        </button>
      </li>)}</ul>
      <Button variant="outline" onClick={()=>openPlan(plan.plan_id)}>查看计划与时间线</Button>
    </article>)}
    <MobileSheet title="计划关联订单详情" open={!!detail} close={()=>setDetail(undefined)}>
      {detail&&<><ArchiveFacts order={detail}/>{detailError&&<p className="mobile-inline-error" role="alert">{detailError}</p>}</>}
    </MobileSheet>
    {loading&&<div className="plan-history-loading"><LoaderCircle aria-label="正在读取计划历史"/></div>}
    {result?.next_cursor!=null&&!loading&&<Button variant="outline" onClick={()=>setCursor(result.next_cursor!)}>更多计划历史</Button>}
  </section>;
}
