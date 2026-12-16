import {useEffect, useState} from "react";
import {api, errorMessage} from "../../api";
import {Button} from "../components/ui/button";
import LinkedOrderSheet from "./LinkedOrderSheet";
import type {ArchivedTrade} from "./ArchivePanel";
import PlanReplay from "./PlanReplay";
import type {LinkedOrder, PlanHistory} from "./PlanHistoryPanel";

type Props = {accountId:string; planId:string; currency:string; online:boolean;
  openPlan(id:string):void; openChart(trade:ArchivedTrade):void};
type Page = {items:PlanHistory[]; next_cursor:number|null};

// Use the archive's fee and deduplication rules. A broker snapshot can omit older exits.
export default function CompletedPlan({accountId,planId,currency,online,openPlan,openChart}:Props) {
  const [record,setRecord]=useState<PlanHistory|null>();
  const [error,setError]=useState("");
  const [retry,setRetry]=useState(0);
  const [selected,select]=useState<LinkedOrder>();
  useEffect(()=>{
    if(!online)return;
    const controller=new AbortController();
    const {signal}=controller;
    setError("");
    async function read(){
      let cursor=0;
      while(!signal.aborted){
        const params=new URLSearchParams({account_id:accountId,cursor:String(cursor),limit:"100"});
        const page=await api<Page>("/trading/history/plans?"+params,undefined,signal);
        if(signal.aborted)return;
        const item=page.items.find(p=>p.plan_id===planId);
        if(item){
          if(item.orders.some(o=>o.account_id!==accountId))throw new Error("历史订单与当前账户不符");
          setRecord(item);
          return;
        }
        if(page.next_cursor==null){setRecord(null);return;}
        if(!Number.isSafeInteger(page.next_cursor)||page.next_cursor<=cursor)throw new Error("历史分页异常");
        cursor=page.next_cursor;
      }
    }
    void read().catch(e=>{if(!signal.aborted)setError(errorMessage(e));});
    return ()=>controller.abort();
  },[accountId,planId,online,retry]);
  if(error)return <div role="alert">已完成 · {error}<Button disabled={!online} onClick={()=>setRetry(r=>r+1)}>重试复盘</Button></div>;
  if(!record)return <p className="plan-sheet-muted">已完成 · {record===null?"未找到可核实的平仓记录":online?"正在核对平仓记录":"离线，暂时无法核对历史"}</p>;
  return <>
    <PlanReplay embedded plan={record} currency={currency} openPlan={openPlan}
      select={select}/>
    <LinkedOrderSheet accountId={accountId} order={selected} online={online}
      close={()=>select(undefined)} openChart={openChart}/>
  </>;
}
