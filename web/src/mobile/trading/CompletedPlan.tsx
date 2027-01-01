import { useTradingEnvironment } from "./environment";
import {useTradingSnapshot} from "./tradingSnapshots";
import {useContext, useEffect, useState} from "react";
import {errorMessage} from "../../api";
import {Button} from "../components/ui/button";
import {ShowLinkedOrder} from "./LinkedOrderSheet";

import PlanReplay from "./PlanReplay";
import type {PlanHistory} from "./PlanHistoryPanel";

type Props = {accountId:string; planId:string; currency:string; online:boolean;
  status: string; initial?:PlanHistory; openPlan(id:string):void; };
type Page = {items:PlanHistory[]; next_cursor:number|null};

// Use the archive's fee and deduplication rules. A broker snapshot can omit older exits.
export default function CompletedPlan({accountId,planId,currency,online,status,initial,openPlan}:Props) {
  const { api } = useTradingEnvironment();
  const key=JSON.stringify(["replay",accountId,planId]);
  const {value:saved,store}=useTradingSnapshot<PlanHistory>(key);
  const [record,setRecord]=useState<PlanHistory|null>();
  const [error,setError]=useState("");
  const [retry,setRetry]=useState(0);
  const select=useContext(ShowLinkedOrder);
  useEffect(()=>{
    if(!online || initial)return;
    const controller=new AbortController();
    const {signal}=controller;
    setError("");
    async function read(){
      let cursor=0;
      while(!signal.aborted){
        const params=new URLSearchParams({account_id:accountId,cursor:String(cursor),limit:"100"});
        const path="/trading/history/plans?"+params;
        const page=await store!.request(path,signal=>api<Page>(path,undefined,signal));
        if(signal.aborted)return;
        const item=page.items.find(p=>p.plan_id===planId);
        if(item){
          if(item.orders.some(o=>o.account_id!==accountId))throw new Error("历史订单与当前账户不符");
          store!.put(key,item);setRecord(item);
          return;
        }
        if(page.next_cursor==null){store!.remove(key);setRecord(null);return;}
        if(!Number.isSafeInteger(page.next_cursor)||page.next_cursor<=cursor)throw new Error("历史分页异常");
        cursor=page.next_cursor;
      }
    }
    void read().catch(e=>{if(!signal.aborted)setError(errorMessage(e));});
    return ()=>controller.abort();
  },[accountId,planId,online,retry,initial]);
  const replay = initial ?? (record===undefined?saved:record);
  if(error&&!replay)return <div role="alert">{status} · {error}<Button disabled={!online} onClick={()=>setRetry(r=>r+1)}>重试复盘</Button></div>;
  if(!replay)return <p className="plan-sheet-muted">{status} · {record===null?"未找到可核实的平仓记录":online?"正在核对平仓记录":"离线，暂时无法核对历史"}</p>;
  return <PlanReplay scoped={!!initial} plan={replay} currency={currency} openPlan={openPlan} select={select}/>;
}
