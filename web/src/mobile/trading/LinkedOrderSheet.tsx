import { useTradingEnvironment } from "./environment";
import {useTradingRead} from "./tradingSnapshots";
import {ReplayChart} from "./OrderChart";
import {createContext} from "react";
import {errorMessage} from "../../api";
import MobileSheet from "../MobileSheet";
import {ArchiveFacts, type ArchivedTrade} from "./ArchivePanel";
import type {LinkedOrder} from "./PlanHistoryPanel";

export const ShowLinkedOrder = createContext<(order:LinkedOrder)=>void>(()=>{});

type Props={accountId:string; order?:LinkedOrder; online:boolean; close():void; openChart(trade:ArchivedTrade):void};

export default function LinkedOrderSheet({accountId,order,online,close,openChart}:Props){
  const { api } = useTradingEnvironment();
  const path=order&&order.account_id===accountId?"/trading/archive/detail?"+new URLSearchParams({account_id:accountId,id:order.id}):"";
  const {value:detail,error:problem}=useTradingRead(path,online,"",signal=>api<ArchivedTrade>(path,undefined,signal),()=>{});
  const error=problem?errorMessage(problem):"";
  const selected=order?.account_id===accountId?order:undefined;
  const verified=detail&&detail.ticket===selected?.ticket&&detail.id===selected?.id&&detail.account_id===accountId?detail:undefined;
  const facts=verified??(selected&&{...selected,close_price:selected.close_price??undefined,profit:selected.profit??undefined,
    net:selected.net??undefined,commission:selected.commission??undefined,swap:selected.swap??undefined,tax:selected.tax??undefined});
  return <MobileSheet className="trading-sheet" title="计划关联订单详情" open={!!selected} close={close}>
    {facts&&<ArchiveFacts order={facts}/>}
    {error?<p role="alert">{error}</p>:verified?<ReplayChart key={verified.id} trade={verified} online={online} openChart={openChart}/>:null}
  </MobileSheet>;
}
