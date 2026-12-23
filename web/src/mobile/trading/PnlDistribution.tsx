import { useState, type CSSProperties, type ReactNode } from "react";
import { Info, LayoutGrid, PanelsTopLeft } from "lucide-react";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { Profit } from "./TradingOrderList";
import { money } from "./format";

export function useDistributionView(preference:string) {
  const [help,setHelp]=useState(false);
  const [area,setArea]=useState(()=>{
    try {return localStorage.getItem(preference)==="area";} catch {return false;}
  });
  function toggle(){
    setArea(!area);
    try {localStorage.setItem(preference,area?"grid":"area");} catch { /* Session only. */ }
  }
  const actions=<>
    <HeaderIconButton icon={area?LayoutGrid:PanelsTopLeft} label={area?"切换为等宽色块":"切换为面积热力图"} onClick={toggle}/>
    <HeaderIconButton icon={Info} label="盈亏计算说明" aria-expanded={help} onClick={()=>setHelp(!help)}/>
  </>;
  return {area,help,actions};
}

export function PnlTotals({label,currency,total,gain,loss,pending,positions}:{
  label:string; currency:string; total?:string; gain?:string; loss?:string; pending?:boolean; positions?:boolean;
}) {
  return <div className="order-pnl-total">
    <div className="order-pnl-label"><span>{label}</span><span>{currency}</span></div>
    <strong data-wide={total!=null && money(total).length>=12 || undefined}>{pending?"统计中…":<Profit value={total}/>}</strong>
    {!pending && <div className="order-pnl-split">
      <div><span>盈利{positions&&"持仓"}</span><b><Profit value={gain}/></b></div>
      <div><span>亏损{positions&&"持仓"}</span><b><Profit value={loss}/></b></div>
    </div>}
  </div>;
}

type Tile={symbol:string; value:string; unknown:boolean; description:ReactNode};
export function PnlTiles({tiles,area,count,history,selected,select}:{
  tiles:Tile[]; area:boolean; count:string; history?:boolean; selected?:string; select(symbol:string):void;
}) {
  const amounts=tiles.map(t=>Number.isFinite(Number(t.value))?Math.abs(Number(t.value)):0);
  const max=Math.max(1,...amounts);
  return <>
    <div className="order-pnl-heading"><span>按品种汇总</span><small>{tiles.length} 个品种 · {count}</small></div>
    <div className="order-pnl-grid" data-layout={area?"area":"grid"}>
      {tiles.map(({symbol,value,unknown,description},index)=>
        <button type="button" key={symbol} className="order-pnl-tile" data-symbol={symbol}
          data-tone={unknown?"unknown":Number(value)>0?"gain":Number(value)<0?"loss":"neutral"}
          style={{"--pnl-span":4+Math.round(amounts[index]/max*6)} as CSSProperties}
          aria-pressed={selected===symbol} aria-label={`筛选 ${symbol}${history?" 历史订单":" 的持仓和挂单"}`}
          onClick={()=>select(symbol)}>
          <strong>{symbol}</strong>
          <b data-wide={money(value).length>10||undefined}>{unknown&&!history?"盈亏待补齐":<Profit value={value}/>}</b>
          <small>{description}</small>
        </button>)}
    </div>
  </>;
}
