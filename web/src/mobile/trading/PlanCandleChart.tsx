import { useEffect, useRef, useState } from "react";
import { prepareChart } from "../../runtime/chart";
import type { ExitLinePoint } from "./trading";

export type PlanBar = {start:number; end:number; source_confirmed:boolean; complete?:boolean;
  open:string; high:string; low:string; close:string};
type Chart = {
  createShape(point:{time:number}, options:object):Promise<string>;
  createMultipointShape(points:{time:number;price:number}[], options:object):Promise<string>;
  removeEntity(id:string):void;
  setVisibleRange(range:{from:number;to:number}): Promise<void>;
};
type Widget = {onChartReady(fn:()=>void):void; activeChart():Chart; remove():void};

// A private widget shares the mobile library but cannot write to the user's chart layout.
export default function PlanCandleChart({symbol,timeframe,bars,selected,points}:{
  symbol:string; timeframe:string; bars:PlanBar[]; selected:number; points:ExitLinePoint[];
}) {
  const host=useRef<HTMLDivElement>(null);
  const [chart,setChart]=useState<Chart>();
  const [failed,setFailed]=useState(false);
  useEffect(()=>{
    let disposed=false, widget:Widget|undefined;
    const resolution=({M1:"1",H1:"60",H4:"240",D1:"1D"} as Record<string,string>)[timeframe];
    const data=bars.map(b=>({time:b.start,open:+b.open,high:+b.high,low:+b.low,close:+b.close}));
    const decimals=Math.max(...bars.slice(-100).map(b=>String(b.close).split(".")[1]?.length??0));
    const supported_resolutions=[resolution];
    const runtime=globalThis as typeof globalThis & {TradingView:{widget:new (options:object)=>Widget}; MW_CHART_LIBRARY_PATH?:string};
    const manifest=document.querySelector<HTMLMetaElement>('meta[name="mw-chart-manifest"]')?.content;
    void prepareChart(manifest).then(()=>{
      if(disposed || !host.current)return;
      widget=new runtime.TradingView.widget({
        container:host.current,library_path:runtime.MW_CHART_LIBRARY_PATH||"/charting_library/",
        autosize:true, symbol, interval:resolution, locale:"zh",timezone:"Asia/Shanghai",
        theme:host.current.closest('[data-theme="dark"]')?"dark":"light",
        disabled_features:["header_widget","left_toolbar","timeframes_toolbar","control_bar","context_menus",
          "use_localstorage_for_settings","save_chart_properties_to_local_storage","create_volume_indicator_by_default"],
        datafeed:{
          onReady:(cb:(x:object)=>void)=>setTimeout(()=>cb({supported_resolutions}),0),
          resolveSymbol:(_:string,cb:(x:object)=>void)=>setTimeout(()=>cb({name:symbol,ticker:symbol,
            description:symbol,type:"forex",exchange:"OMS",listed_exchange:"OMS",session:"24x7",timezone:"Etc/UTC",
            minmov:1,pricescale:10**decimals,has_intraday:true,has_daily:true,volume_precision:0,
            intraday_multipliers:[resolution],supported_resolutions,data_status:"endofday"}),0),
          getBars:(_:unknown,_res:string,q:{to:number;countBack:number},cb:(rows:object[],meta:object)=>void)=>{
            const rows=data.filter(b=>b.time<q.to*1000).slice(-q.countBack);
            setTimeout(()=>cb(rows,{noData:!rows.length}),0);
          },
          subscribeBars:()=>{}, unsubscribeBars:()=>{}, searchSymbols:(_:string,_a:string,_b:string,cb:(rows:[])=>void)=>cb([]),
        }
      });
      widget.onChartReady(()=>{if(!disposed)setChart(widget!.activeChart());});
    }).catch(()=>{if(!disposed)setFailed(true);});
    return ()=>{disposed=true;widget?.remove();};
  },[bars,symbol,timeframe]);
  useEffect(()=>{
    if(!chart || !bars[selected])return;
    let stale=false;
    const ids:string[]=[];
    const options={lock:true,disableSelection:true,disableSave:true,disableUndo:true};
    const track=(id:string)=>{if(stale)chart.removeEntity(id);else ids.push(id);};
    const time=(i:number)=>bars[i].start/1000;
    void chart.createShape({time:time(selected)},{...options,shape:"vertical_line",overrides:{linecolor:"#3b82f6"}})
      .then(track).catch(()=>{if(!stale)setFailed(true);});
    if(points.length===2)void chart.createMultipointShape(points.map(p=>({time:p.start/1000,price:+p.price})),
      {...options,shape:"trend_line",overrides:{extendRight:true,linecolor:"#2563eb",linewidth:2}})
      .then(track).catch(()=>{if(!stale)setFailed(true);});
    if(bars.length>1)void chart.setVisibleRange({from:time(Math.max(0,selected-24)),to:time(Math.min(bars.length-1,selected+8))}).catch(()=>{});
    return ()=>{stale=true;for(const id of ids)chart.removeEntity(id);};
  },[bars,chart,points,selected]);
  return <div className="plan-candle-chart" data-base-ui-swipe-ignore>
    <div style={{height:"100%"}} ref={host} data-ready={!!chart}/>
    {failed&&<small>图表暂不可用，仍可按确认柱时间和价格定位</small>}
  </div>;
}
