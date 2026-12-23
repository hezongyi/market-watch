import {ChevronRight, X} from "lucide-react";
import ArchivePanel, {type ArchivedTrade} from "./ArchivePanel";
import PlanHistoryPanel, {type PlanHistory} from "./PlanHistoryPanel";
import type {MonthlySelection} from "./MonthlyPnl";
import {HistoryChoice, historySummary, type HistoryFilters} from "./ArchiveFilters";
import type {Account} from "./trading";
import "./plan-history.css";

export default function TradingHistoryPanel({account,filters,monthly,clearMonth,clearSymbol,active,surface,online,refresh,openChart,openPlan,plans,setPlans,openFilters}:{
  account:Account;filters:HistoryFilters;monthly?:MonthlySelection;clearMonth():void;clearSymbol():void;active:boolean;
  plans:boolean; setPlans(value:boolean):void; openFilters():void;
  surface:React.RefObject<HTMLDivElement|null>;online:boolean;refresh:number;openChart(trade:ArchivedTrade):void;openPlan(id:string,record?:PlanHistory):void;
}) {
  const canShowPlans=!account.archive_account_ids&&!monthly&&filters.group==="closed";
  return <section className="trading-history-view" data-offline={!online||undefined}>
    {canShowPlans && <HistoryChoice label="历史查看方式" items={[{value:"orders",label:"按订单"},{value:"plans",label:"按计划"}]}
      value={plans?"plans":"orders"} change={value=>{
        setPlans(value==="plans");
        if(surface.current)surface.current.scrollTop=0;
      }}/>}
    {!monthly && <div className="archive-filter-summary-row">
      <button type="button" className="archive-filter-summary" aria-haspopup="dialog" onClick={openFilters}>
        {historySummary({...filters,symbol:""})}<ChevronRight size={15}/>
      </button>
      {filters.symbol ? <button type="button" className="archive-symbol-chip" onClick={clearSymbol}
        aria-label={`清除 ${filters.symbol} 品种筛选`}>{filters.symbol}<X size={14}/></button> : <small>券商时间</small>}
    </div>}
    {!plans||!canShowPlans
      ? <ArchivePanel account={account} filters={filters} monthly={monthly} clearMonth={clearMonth}
          active={active} surface={surface} online={online} refresh={refresh} openChart={openChart} openPlan={openPlan}/>
      : <PlanHistoryPanel surface={surface} account={account} filters={filters} active={active} online={online} refresh={refresh} openPlan={openPlan}/>}
  </section>;
}
