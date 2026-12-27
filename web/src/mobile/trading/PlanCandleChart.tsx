import {usePalette,overrides} from "../candlePalette";
import { trendConflict } from "./chartData";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { prepareChart } from "../../runtime/chart";
import type { ExitLinePoint } from "./trading";

export type PlanBar = {start:number; end:number; source_confirmed:boolean; observed_minutes?:number; time_closed?:boolean; complete?:boolean; session_conflict?:boolean;
  open:string; high:string; low:string; close:string};
type Chart = {
  createShape(point:{time:number}, options:object):Promise<string>;
  createMultipointShape(points:{time:number;price:number}[], options:object):Promise<string>;
  removeEntity(id:string):void;
  setVisibleRange(range:{from:number;to:number}): Promise<void>;
};
type Widget = {onChartReady(fn:()=>void):void; activeChart():Chart; remove():void};

// OMS projects in confirmed-bar space. A weekend or a missing interval contributes no slope.
export function trendAt(bars: PlanBar[], points: ExitLinePoint[], index:number) {
  if(points.length!==2 || trendConflict(bars,points[0].start))return;
  const [a,b]=points.map(point=>bars.findIndex(bar=>bar.start===point.start));
  if(a<0 || b<=a || index<a)return;
  const value=+points[0].price+(+points[1].price-+points[0].price)*(index-a)/(b-a);
  return Number.isFinite(value)?value:undefined;
}

// TradingView uses midnight day keys. NY17 opens at 21 or 22 UTC for the next trading day.
// UTC opens stay unchanged. The picker always persists the original timestamp.
function chartTime(start:number, timeframe:string) {
  return timeframe==="D1" ? Math.round(start/86400000)*86400000 : start;
}

// A private widget shares the mobile library but cannot write to the user's chart layout.
type Props = {
  symbol:string; timeframe:string; bars:PlanBar[]; selected:number; points:ExitLinePoint[];
};
function FullChart({symbol,timeframe,bars,selected,points,fallback}:Props & {fallback():void}) {
  const {colors}=usePalette();
  const host=useRef<HTMLDivElement>(null);
  const [chart,setChart]=useState<Chart>();
  const [failed,setFailed]=useState(false);
  const liveChart = useRef<Chart | null>(null);
  const onFailure=useRef(fallback);
  onFailure.current=fallback;
  useEffect(()=>{
    if(failed){onFailure.current();return;}
    if(chart)return;
    const timeout=window.setTimeout(()=>onFailure.current(),12000);
    return ()=>window.clearTimeout(timeout);
  },[chart,failed]);
  useLayoutEffect(()=>{
    let disposed=false, widget:Widget|undefined;
    const resolution=({M1:"1",H1:"60",H4:"240",D1:"1D"} as Record<string,string>)[timeframe];
    const data=bars.map(b=>({time:chartTime(b.start,timeframe),open:+b.open,high:+b.high,low:+b.low,close:+b.close}));
    const decimals=Math.max(...bars.slice(-100).map(b=>String(b.close).split(".")[1]?.length??0));
    const supported_resolutions=[resolution];
    const runtime=globalThis as typeof globalThis & {TradingView:{widget:new (options:object)=>Widget}; MW_CHART_LIBRARY_PATH?:string};
    const manifest=document.querySelector<HTMLMetaElement>('meta[name="mw-chart-manifest"]')?.content;
    void prepareChart(manifest).then(()=>{
      if(disposed || !host.current)return;
      widget=new runtime.TradingView.widget({
        container:host.current,library_path:runtime.MW_CHART_LIBRARY_PATH||"/charting_library/",
        overrides:overrides(colors),settings_overrides:overrides(colors),
        autosize:true, symbol, interval:resolution, locale:"zh",timezone:"Asia/Shanghai",
        theme:host.current.closest('[data-theme="dark"]')?"dark":"light",
        // Match the mobile chart bootstrap. Android WebView rejects blob: subframes.
        enabled_features:["iframe_loading_same_origin","disable_resolution_rebuild"],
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
      widget.onChartReady(()=>{
        if(disposed)return;
        liveChart.current = widget!.activeChart();
        setChart(liveChart.current);
      });
    }).catch(()=>{if(!disposed)setFailed(true);});
    return ()=>{
      // Release the widget before React detaches its iframe. It owns all remaining shapes.
      disposed=true;
      liveChart.current=null;
      try { widget?.remove(); } catch { console.warn("Anchor chart cleanup failed"); }
    };
  },[bars,symbol,timeframe,colors]);
  useEffect(()=>{
    if(!chart || chart!==liveChart.current || !bars[selected])return;
    let stale=false;
    const ids:string[]=[];
    const options={lock:true,disableSelection:true,disableSave:true,disableUndo:true};
    const remove=(id:string)=>{
      if(liveChart.current!==chart)return;
      try { chart.removeEntity(id); } catch { console.warn("Anchor marker cleanup failed"); }
    };
    const track=(id:string)=>{if(stale)remove(id);else ids.push(id);};
    const time=(i:number)=>chartTime(bars[i].start,timeframe)/1000;
    void chart.createShape({time:time(selected)},{...options,shape:"vertical_line",overrides:{linecolor:"#3b82f6"}})
      .then(track).catch(()=>{if(!stale)setFailed(true);});
    const latest=trendAt(bars,points,bars.length-1);
    if(latest!==undefined)void chart.createMultipointShape([
      {time:chartTime(points[0].start,timeframe)/1000,price:+points[0].price},
      {time:time(bars.length-1),price:latest}],
      {...options,shape:"trend_line",overrides:{extendRight:true,linecolor:"#2563eb",linewidth:2}})
      .then(track).catch(()=>{if(!stale)setFailed(true);});
    if(bars.length>1)void chart.setVisibleRange({from:time(Math.max(0,selected-24)),to:time(Math.min(bars.length-1,selected+8))}).catch(()=>{});
    return ()=>{stale=true;for(const id of ids)remove(id);};
  },[bars,chart,points,selected,timeframe]);
  return <div style={{height:"100%"}}>
    <div style={{height:"100%",opacity:chart?1:0,transition:"opacity .15s"}} ref={host} data-ready={!!chart}/>
    {!chart && <div className="anchor-bootstrap" aria-hidden="true" inert>
      <AnchorPreview preview bars={bars} symbol={symbol} timeframe={timeframe} selected={selected} points={points}/>
    </div>}
    {failed&&<small>图表暂不可用，仍可按确认柱时间和价格定位</small>}
  </div>;
}

// Render confirmed bars synchronously even if the WebView cannot initialize a widget.
const zoomLevels=[11,17,27,41,65,97];
function AnchorPreview({ bars, selected, points, symbol, timeframe, preview=false }: Props & {preview?:boolean}) {
  const {colors}=usePalette();
  const [zoom,setZoom]=useState(2);
  const pinch=useRef<{distance:number;zoom:number}|null>(null);
  const count=zoomLevels[zoom];
  const start=Math.max(0,Math.min(selected-Math.floor(count*2/3),bars.length-count));
  const visible=bars.slice(start,start+count);
  const spacing=270/count;
  const endPrice=trendAt(bars,points,start+visible.length-1);
  const anchors = points.map(point => ({
    index: bars.findIndex(bar => bar.start === point.start) - start,
    price: Number(point.price),
  })).filter(point => point.index >= -start);
  const inView = anchors.filter(point => point.index >= 0 && point.index < visible.length);
  const high = Math.max(...visible.map(bar => +bar.high), ...inView.map(point => point.price));
  const low = Math.min(...visible.map(bar => +bar.low), ...inView.map(point => point.price));
  const precision = Math.min(10, Math.max(...visible.flatMap(bar =>
    [bar.high, bar.low, bar.close].map(value => String(value).split(".")[1]?.length ?? 0))));
  const x = (index: number) => 2+(index+0.5)*spacing;
  const y = (price: number) => high === low ? 123 : 36 + 174 * (high - price) / (high - low);
  const cursor = x(selected - start);
  return <><svg role="img" aria-label={symbol + " " + timeframe + " 已确认 K 线"} data-ready={!preview}
    viewBox="0 0 360 228" width="100%" height="100%" style={{background:colors.paper,color:colors.text,display:"block",touchAction:"none"}}
    onTouchStart={e=>{
      const [a,b]=Array.from(e.touches);
      pinch.current=b?{distance:Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY),zoom}:null;
    }}
    onTouchMove={e=>{
      const [a,b]=Array.from(e.touches);
      const initial=pinch.current;
      if(!b || !initial?.distance)return;
      const ratio=Math.hypot(a.clientX-b.clientX,a.clientY-b.clientY)/initial.distance;
      const level=initial.zoom-Math.round(Math.log(Math.max(0.1,ratio))/Math.log(1.5));
      setZoom(Math.max(0,Math.min(zoomLevels.length-1,level)));
    }}
    onTouchEnd={()=>{pinch.current=null;}} onTouchCancel={()=>{pinch.current=null;}}>
    <text x="8" y="19" fill="currentColor" fontSize="13">{symbol} · {timeframe}</text>
    {(high === low ? [0] : [0,1,2,3,4]).map(i => {
      const price = high - (high - low) * i / 4;
      return <g key={i}>
        <path d={`M0 ${y(price)}H274`} stroke="currentColor" opacity=".1"/>
        <text x="353" y={y(price)+4} textAnchor="end" fill="currentColor" fontSize="11">{price.toFixed(precision)}</text>
      </g>;
    })}
    <rect x={cursor-spacing/2} y="25" width={spacing} height="195" fill="#3984ff" opacity=".22"/>
    <path d={`M${cursor} 25v195`} stroke="#3984ff" strokeDasharray="3 2"/>
    {visible.map((bar,i) => {
      const color = +bar.close >= +bar.open ? colors.up : colors.down;
      return <g key={bar.start} data-bar={bar.start}>
        <line x1={x(i)} x2={x(i)} y1={y(+bar.high)} y2={y(+bar.low)} stroke={color.stroke}/>
        <rect x={x(i)-spacing*.35} y={y(Math.max(+bar.open,+bar.close))} width={spacing*.7}
          height={Math.max(1,Math.abs(y(+bar.open)-y(+bar.close)))} stroke={color.stroke} strokeWidth={colors.outlined?1:0} fill={color.fill}/>
      </g>;
    })}
    <svg y="25" width="274" height="200" overflow="hidden">
      {endPrice!==undefined && <line data-trend-end={endPrice} x1={x(anchors[0].index)} y1={y(anchors[0].price)-25}
        x2={x(visible.length-1)} y2={y(endPrice)-25} stroke="#3984ff" strokeWidth="2"/>}
      {inView.map(point => <circle key={point.index} cx={x(point.index)} cy={y(point.price)-25}
        r="4" fill="#2563eb" stroke="white" strokeWidth="1.5"/>)}
    </svg>
  </svg>
  <div className="anchor-zoom">
    <button type="button" aria-label="缩小 K 线" disabled={zoom===zoomLevels.length-1} onClick={()=>setZoom(zoom+1)}>−</button>
    <button type="button" aria-label="放大 K 线" disabled={!zoom} onClick={()=>setZoom(zoom-1)}>+</button>
  </div></>;
}

export default function PlanCandleChart({full,fallback,...props}:Props & {full:boolean;fallback():void}) {
  return <div className="plan-candle-chart" data-base-ui-swipe-ignore style={{position:"relative",display:"block",background:"var(--background)"}}>
    {full ? <FullChart {...props} fallback={fallback}/> : <AnchorPreview {...props}/>}
  </div>;
}
