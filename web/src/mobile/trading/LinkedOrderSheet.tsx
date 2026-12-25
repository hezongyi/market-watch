import {ReplayChart} from "./OrderChart";
import {createContext, useEffect, useState} from "react";
import {api, errorMessage} from "../../api";
import {Button} from "../components/ui/button";
import MobileSheet from "../MobileSheet";
import {ArchiveFacts, type ArchivedTrade} from "./ArchivePanel";
import type {LinkedOrder} from "./PlanHistoryPanel";

export const ShowLinkedOrder = createContext<(order:LinkedOrder)=>void>(()=>{});

type Props={accountId:string; order?:LinkedOrder; online:boolean; close():void; openChart(trade:ArchivedTrade):void};

export default function LinkedOrderSheet({accountId,order,online,close,openChart}:Props){
  const [detail,setDetail]=useState<ArchivedTrade>();
  const [error,setError]=useState("");
  useEffect(()=>{
    setError("");
    setDetail(undefined);
    if(!online||!order||order.account_id!==accountId)return;
    const controller=new AbortController();
    const params=new URLSearchParams({account_id:accountId,id:order.id});
    void api<ArchivedTrade>("/trading/archive/detail?"+params,undefined,controller.signal).then(value=>{
      if(controller.signal.aborted)return;
      if(value.account_id!==accountId||value.id!==order.id||value.ticket!==order.ticket)
        throw new Error("订单与当前账户或所选记录不符");
      setDetail(value);
    }).catch(e=>{if(!controller.signal.aborted)setError(errorMessage(e));});
    return ()=>controller.abort();
  },[order?.id,order?.ticket,order?.account_id,online,accountId]);

  const selected=order?.account_id===accountId?order:undefined;
  const verified=detail&&detail.id===selected?.id&&detail.account_id===accountId?detail:undefined;
  const facts=verified??(selected&&{...selected,close_price:selected.close_price??undefined,profit:selected.profit??undefined,
    net:selected.net??undefined,commission:selected.commission??undefined,swap:selected.swap??undefined,tax:selected.tax??undefined});
  return <MobileSheet className="trading-sheet" title="计划关联订单详情" open={!!selected} close={close}>
    {facts&&<ArchiveFacts order={facts}/>}
    {verified&&<ReplayChart trade={verified} online={online}/>}
    {error?<p role="alert">{error}</p>:verified?.chart?.reason?<p>{verified.chart.reason}</p>:
      <Button disabled={!online||!verified?.chart?.symbol||!verified.open_price||!verified.close_price}
        onClick={()=>{if(verified){openChart(verified);}}}>查看成交图表</Button>}
  </MobileSheet>;
}
