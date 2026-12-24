import { useEffect, useLayoutEffect, useRef, useState } from "react";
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
function FullChart({symbol,timeframe,bars,selected,points}:{
  symbol:string; timeframe:string; bars:PlanBar[]; selected:number; points:ExitLinePoint[];
}) {
  const host=useRef<HTMLDivElement>(null);
  const [chart,setChart]=useState<Chart>();
  const [failed,setFailed]=useState(false);
  const liveChart = useRef<Chart | null>(null);
  useLayoutEffect(()=>{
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
        // Match the mobile chart bootstrap. Android WebView rejects blob: subframes.
        enabled_features:["iframe_loading_same_origin"],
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
  },[bars,symbol,timeframe]);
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
    const time=(i:number)=>bars[i].start/1000;
    void chart.createShape({time:time(selected)},{...options,shape:"vertical_line",overrides:{linecolor:"#3b82f6"}})
      .then(track).catch(()=>{if(!stale)setFailed(true);});
    if(points.length===2)void chart.createMultipointShape(points.map(p=>({time:p.start/1000,price:+p.price})),
      {...options,shape:"trend_line",overrides:{extendRight:true,linecolor:"#2563eb",linewidth:2}})
      .then(track).catch(()=>{if(!stale)setFailed(true);});
    if(bars.length>1)void chart.setVisibleRange({from:time(Math.max(0,selected-24)),to:time(Math.min(bars.length-1,selected+8))}).catch(()=>{});
    return ()=>{stale=true;for(const id of ids)remove(id);};
  },[bars,chart,points,selected]);
  return <div style={{height:"100%"}}>
    <div style={{height:"100%"}} ref={host} data-ready={!!chart}/>
    {failed&&<small>图表暂不可用，仍可按确认柱时间和价格定位</small>}
  </div>;
}

// Render confirmed bars synchronously even if the WebView cannot initialize a widget.
type Props = Parameters<typeof FullChart>[0];
function AnchorPreview({ bars, selected, points, symbol, timeframe }: Props) {
  const start = Math.max(0, Math.min(selected - 18, bars.length - 27));
  const visible = bars.slice(start, start + 27);
  const anchors = points.map(point => ({
    index: bars.findIndex(bar => bar.start === point.start) - start,
    price: Number(point.price),
  })).filter(point => point.index >= -start);
  const inView = anchors.filter(point => point.index >= 0 && point.index < visible.length);
  const high = Math.max(...visible.map(bar => +bar.high), ...inView.map(point => point.price));
  const low = Math.min(...visible.map(bar => +bar.low), ...inView.map(point => point.price));
  const precision = Math.min(10, Math.max(...visible.flatMap(bar =>
    [bar.high, bar.low, bar.close].map(value => String(value).split(".")[1]?.length ?? 0))));
  const x = (index: number) => 10 + index * 10;
  const y = (price: number) => high === low ? 123 : 36 + 174 * (high - price) / (high - low);
  const cursor = x(selected - start);
  return <svg role="img" aria-label={symbol + " " + timeframe + " 已确认 K 线"} data-ready="true"
    viewBox="0 0 360 228" width="100%" height="100%" style={{display:"block"}}>
    <text x="8" y="19" fill="currentColor" fontSize="13">{symbol} · {timeframe}</text>
    {(high === low ? [0] : [0,1,2,3,4]).map(i => {
      const price = high - (high - low) * i / 4;
      return <g key={i}>
        <path d={`M0 ${y(price)}H274`} stroke="currentColor" opacity=".1"/>
        <text x="353" y={y(price)+4} textAnchor="end" fill="currentColor" fontSize="11">{price.toFixed(precision)}</text>
      </g>;
    })}
    <rect x={cursor-5} y="25" width="10" height="195" fill="#3984ff" opacity=".22"/>
    <path d={`M${cursor} 25v195`} stroke="#3984ff" strokeDasharray="3 2"/>
    {visible.map((bar,i) => {
      const color = +bar.close >= +bar.open ? "#009688" : "#ef4444";
      return <g key={bar.start} data-bar={bar.start}>
        <line x1={x(i)} x2={x(i)} y1={y(+bar.high)} y2={y(+bar.low)} stroke={color}/>
        <rect x={x(i)-3.5} y={y(Math.max(+bar.open,+bar.close))} width="7"
          height={Math.max(1,Math.abs(y(+bar.open)-y(+bar.close)))} fill={color}/>
      </g>;
    })}
    <svg y="25" width="274" height="200" overflow="hidden">
      {anchors.length === 2 && <line x1={x(anchors[0].index)} y1={y(anchors[0].price)-25}
        x2={x(anchors[1].index)} y2={y(anchors[1].price)-25} stroke="#3984ff" strokeWidth="2"/>}
      {inView.map(point => <circle key={point.index} cx={x(point.index)} cy={y(point.price)-25}
        r="4" fill="#2563eb" stroke="white" strokeWidth="1.5"/>)}
    </svg>
  </svg>;
}

export default function PlanCandleChart(props: Props) {
  const [full, setFull] = useState(false);
  return <div className="plan-candle-chart" data-base-ui-swipe-ignore style={{position:"relative",display:"block",background:"var(--background)"}}>
    {full ? <FullChart {...props}/> : <AnchorPreview {...props}/>}
    <button type="button" onClick={() => setFull(!full)}
      style={{position:"absolute",top:4,right:8,width:"auto",height:30,minHeight:0,padding:"0 10px",borderRadius:16,fontSize:12}}>
      {full ? "简洁图" : "完整图"}
    </button>
  </div>;
}
