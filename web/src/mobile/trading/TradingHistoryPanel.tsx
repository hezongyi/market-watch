import {useEffect, useState} from "react";
import {Button} from "../components/ui/button";
import ArchivePanel, {type ArchivedTrade} from "./ArchivePanel";
import PlanHistoryPanel, {type PlanHistory} from "./PlanHistoryPanel";
import type {MonthlySelection} from "./MonthlyPnl";
import type {HistoryFilters} from "./ArchiveFilters";
import type {Account} from "./trading";
import "./plan-history.css";

export default function TradingHistoryPanel({account,filters,monthly,clearMonth,clearSymbol,active,surface,online,refresh,openChart,openPlan}:{
  account:Account;filters:HistoryFilters;monthly?:MonthlySelection;clearMonth():void;clearSymbol():void;active:boolean;
  surface:React.RefObject<HTMLDivElement|null>;online:boolean;refresh:number;openChart(trade:ArchivedTrade):void;openPlan(id:string,record?:PlanHistory):void;
}) {
  const [mode,setMode]=useState<"orders"|"plans">("orders");
  useEffect(()=>{if(monthly)setMode("orders");},[monthly]);
  const canShowPlans=!account.archive_account_ids&&!monthly&&filters.group==="closed";
  return <section className="trading-history-view">
    <div className="trading-history-switch" role="group" aria-label="历史查看方式">
      <Button variant={mode==="orders"?"default":"outline"} aria-pressed={mode==="orders"} onClick={()=>setMode("orders")}>按订单</Button>
      <Button variant={mode==="plans"?"default":"outline"} aria-pressed={mode==="plans"} disabled={!canShowPlans}
        title={!canShowPlans?"计划历史仅适用于已平仓记录":"按计划查看已关联历史"} onClick={()=>setMode("plans")}>按计划</Button>
    </div>
    {!canShowPlans&&<p className="trading-history-hint">当前记录类型下按计划不可用。选择“已平仓”查看计划关联。</p>}
    {mode==="orders"||!canShowPlans
      ? <ArchivePanel account={account} filters={filters} monthly={monthly} clearMonth={clearMonth} clearSymbol={clearSymbol}
          active={active} surface={surface} online={online} refresh={refresh} openChart={openChart} openPlan={openPlan}/>
      : <PlanHistoryPanel account={account} filters={filters} active={active} online={online} refresh={refresh} openPlan={openPlan}/ >}
  </section>;
}
