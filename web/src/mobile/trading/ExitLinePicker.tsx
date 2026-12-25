import { useEffect, useMemo, useRef, useState } from "react";
import { readBars, useEntryBars } from "./planBars";
import { errorMessage } from "../../api";
import { ChevronLeft, ChevronRight, ChevronsRight, Pencil } from "lucide-react";
import { displayLocalTime, displayOffset } from "../displayTime";
import MobileSheet from "../MobileSheet";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { decimalPlaces, displayDecimal } from "./format";
import type { ExitLinePoint, CaptureSource } from "./trading";

import CandleSurface from "./CandleSurface";
import {ChartCredit,ChartBoundary} from "./TradeChartPage";
import {validBars,selectableBar,trendConflict} from "./chartData";
import PlanCandleChart, { trendAt, type PlanBar as Bar } from "./PlanCandleChart";
type Props = { symbol: string; side: string; candle: CaptureSource & { timeframe:string };
  value: ExitLinePoint[]; single?: boolean; close(): void; frames?: string[]; apply(points: ExitLinePoint[], timeframe:string): void };

export default function ExitLinePicker(props: Props) {
  const {symbol,candle}=props;
  return <BoundPicker key={JSON.stringify([symbol,candle.composite_id,candle.revision_id])} {...props}/>;
}

function BoundPicker(props: Props) {
  const {symbol, single, close, candle, frames=["H4","D1"]} = props;
  const [frame, setFrame] = useState(candle.timeframe);
  const drafts = useRef<Record<string,ExitLinePoint[]>>({[candle.timeframe]:props.value});
  const [view,setView]=useState<"light"|"full"|"simple">("light");
  const [loaded,setLoaded]=useState<{frame:string;bars:Bar[]}>();
  const first=useMemo(()=>drafts.current[frame]?.[0]?.start,[frame]);
  const {bars,failed,empty,retry}=useEntryBars(candle,frame,first);
  const pending=loaded?.frame!==frame;
  const blocked=candle.composite_id.startsWith("mt4-btc:")||!candle.revision_id||!candle.calendar;
  useEffect(()=>{
    if(bars?.length)setLoaded({frame,bars});
  },[frame,bars]);

  return <MobileSheet title={single?`${symbol} · 图表取价`:`${symbol} · 趋势线锚点`} className="exit-line-picker" fullHeight close={close}>
    <div className="anchor-toolbar">
      <div role="group" aria-label="图表周期">
        {frames.map(v=><button key={v} type="button" aria-pressed={v===frame} onClick={()=>{
          if(v!==frame){setFrame(v);}
        }}>{v}</button>)}
      </div>
      <div>{(["light","full","simple"] as const).filter(v=>v!==view).map(v=>
        <button key={v} type="button" onClick={()=>setView(v)}>{{light:"交互图",full:"完整图",simple:"简洁图"}[v]}</button>)}</div>
    </div>
    <div className="anchor-stage" aria-busy={pending}>
      {loaded && <div className="anchor-session" inert={pending}>
        <PickerSession key={loaded.frame} {...props} initial={loaded.bars} fresh={bars===loaded.bars && !pending} candle={{...candle,timeframe:loaded.frame}}
          value={drafts.current[loaded.frame]??[]} remember={points=>{drafts.current[loaded.frame]=points;}}
          view={view} fallback={()=>setView("simple")}/>
      </div>}
      {!pending && (failed||empty) && <button type="button" onClick={retry}>{empty?"暂无已确认 K 线":"上次行情"} · 重试</button>}
      {pending && <div className="anchor-wait" role="status">
        {blocked ? <span>此来源不可取价</span> : failed||empty ? <Button type="button" variant="secondary" onClick={retry}>{empty?"暂无已确认 K 线":"行情读取失败"} · 重试</Button>
          : <span>{navigator.onLine?"正在读取 "+frame+"…":"离线 · 等待重连"}</span>}
      </div>}
    </div>
  </MobileSheet>;
}

function PickerSession({ symbol, side, candle, value, single=false, close, apply, remember, view, fallback, initial, fresh }:
  Props & {fresh:boolean;initial:Bar[]; remember(points:ExitLinePoint[]):void; view:"light"|"full"|"simple"; fallback():void}) {
  const [bars, setBars] = useState(initial);
  const olderRequest=useRef<AbortController|null>(null);
  useEffect(()=>()=>olderRequest.current?.abort(),[]);
  const [anchor,setAnchor]=useState<0|1>(0);
  const repeat=useRef<number|undefined>(undefined);
  const repeated=useRef(false);
  const [loading,setLoading]=useState(false);
  const [notice,setNotice]=useState("");
  const stop=()=>window.clearInterval(repeat.current);
  useEffect(()=>stop,[]);
  const [selected, setSelected] = useState(()=>{
    const index=initial.findIndex(row=>row.start===value[0]?.start);
    return index>=0?index:initial.length-1;
  });
  const [points, setPoints] = useState<ExitLinePoint[]>(value);
  const [field, setField] = useState<ExitLinePoint["field"]>(value[0]?.field ?? (side === "sell" ? "high" : "low"));
  const [price, setPrice] = useState(value[0]?.price ?? "");
  const bar = bars[selected];
  useEffect(()=>{
    if(initial===bars)return;
    const merged=bars.filter(b=>b.start<initial[0].start).concat(initial);
    const index=merged.findIndex(b=>b.start===bar.start);
    setBars(merged);
    setSelected(index<0?merged.length-1:index);
  },[initial]);
  const writable=fresh && validBars(bars) && navigator.onLine && !document.hidden;
  const precision=useMemo(()=>Math.max(...bars.slice(-100).flatMap(row=>
    [row.open,row.high,row.low,row.close].map(decimalPlaces))),[bars]);

  async function older() {
    if(loading || !bars.length || !fresh)return;
    setLoading(true);
    const abort=new AbortController();
    olderRequest.current=abort;
    try {
      const earlier=(await readBars(candle,bars[0].start,abort.signal)).filter(b=>b.start<bars[0].start);
      if(abort.signal.aborted)return;
      if(!earlier.length){setNotice("已到最早确认柱");return;}
      if(!validBars(earlier))throw Error("历史行情无效");
      setBars(current=>[...earlier,...current]);
      setSelected(i=>i+earlier.length);
      setNotice("");
    } catch(reason){setNotice(errorMessage(reason));}
    finally {setLoading(false);}
  }
  const matches = points.every(point=>{
    const row=bars.find(item=>item.start===point.start);
    return row && selectableBar(row) && (point.field==="price" || Number(row[point.field])===Number(point.price));
  });
  const conflict=!single && trendConflict(bars,points[0]?.start);
  const line=matches && !conflict ? trendAt(bars,points,bars.length-1) : undefined;
  function move(delta:number) {
    setSelected(i=>Math.max(0,Math.min(i+delta,bars.length-1)));
  }
  function choose(index:0|1) {
    setAnchor(index);
    const point=points[index];
    if(!point)return;
    const i=bars.findIndex(b=>b.start===point.start);
    if(i>=0)setSelected(i);
    setField(point.field);setPrice(point.price);
  }
  const pointPrice = bar && (field === "price" ? price : String(bar[field]));
  function setPoint(index: number) {
    if (!validPrice || invalidOrder || !bar || !pointPrice || !(Number(pointPrice) > 0)
        || points.some((point, i) => i !== index && point.start === bar.start)) return;
    const next = [...points];
    next[index] = {start:bar.start, field, price:pointPrice};
    setPoints(next);remember(next);
    if(!index && !points[1]){setAnchor(1);move(1);}
  }

  const latest=bars.length-1;
  const invalidOrder=anchor===1 ? !points[0] || bar.start<=points[0].start :
    points[1] ? bar.start>=points[1].start : selected===latest;
  const validPrice=writable && selectableBar(bar) && Number.isFinite(Number(pointPrice)) && Number(pointPrice)>0;
  const hint=conflict ? "趋势线经过冲突柱，请重选起点" : !matches ? "行情已变化，请重选" : invalidOrder ?
    (anchor===1?"终点应晚于起点":points[1]?"起点应早于终点":"向前选取起点") :
    anchor===0?"选择起点":"选择终点";
  const pendingEdit=!!points[anchor] && (bar.start!==points[anchor].start ||
    field!==points[anchor].field || Number(pointPrice)!==Number(points[anchor].price));
  const prices=[["open","开"],["high","高"],["low","低"],["close","收"]] as const;
  const legacy=<PlanCandleChart full={view==="full"} fallback={fallback} key={bars[0].start} symbol={symbol}
      timeframe={candle.timeframe} bars={bars} selected={selected} points={matches&&!conflict?points:[]}/>;
  return <>
    {view==="light"&&validBars(bars)?<ChartBoundary fallback={legacy}>
      <div className="plan-candle-chart" data-base-ui-swipe-ignore style={{position:"relative"}}>
        <CandleSurface anchor bars={bars} points={matches&&!conflict?points:undefined} digits={precision}
          levels={[]} fail={fallback} cursor={{bar,price:validPrice?Number(pointPrice):+bar.close}}
          select={c=>{if(c){const i=bars.indexOf(c.bar);if(i>=0)setSelected(i)}}}/>
      </div>
    </ChartBoundary>:legacy}
    <div className="exit-line-controls">
      {!writable ? <small>上次行情 · 仅供查看</small> : !selectableBar(bar) && <small>该柱时段冲突，无法取价</small>}
      <div className="anchor-caption">
        <span>{displayLocalTime(bar.start)} <small>{displayOffset(bar.start)}</small></span>
        <button type="button" disabled={selected===latest} onClick={()=>setSelected(latest)}>最新<ChevronsRight size={16}/></button>
      </div>
      <div className="anchor-step">
        {[-1,1].map(delta=>
          <Button key={delta} aria-label={delta<0?"上一根":"下一根"} type="button" variant="secondary" disabled={!bars[selected+delta]}
            onPointerDown={event=>{stop();repeated.current=false;event.currentTarget.setPointerCapture(event.pointerId);
              repeat.current=window.setInterval(()=>{repeated.current=true;move(delta);},240);}}
            onPointerCancel={stop} onPointerUp={stop} onLostPointerCapture={stop}
            onClick={event=>{if(!event.detail || !repeated.current)move(delta);}}>
              {delta<0?<ChevronLeft size={20}/>:<ChevronRight size={20}/>}</Button>)}
        <Input aria-label="选中 K 线" type="range" min={0} max={latest} value={selected}
          onChange={event=>setSelected(+event.target.value)} />
      </div>
      {selected===0 && <Button type="button" variant="outline" disabled={loading} onClick={()=>void older()}>{loading?"正在读取…":"加载更早 K 线"}</Button>}
      {notice && <small>{notice}</small>}
      {single ? <>
        <MobileSelect label="取价方式" value={field} onChange={value=>setField(value as ExitLinePoint["field"])}
          items={[{value:"open",label:"开盘价"}, {value:"high",label:"最高价"}, {value:"low",label:"最低价"}, {value:"close",label:"收盘价"}, {value:"price",label:"手填价格"}]} />
        <p>选中价格 · {pointPrice}</p>
      </> : <div className="anchor-quotes" role="group" aria-label="锚点取价">
        {prices.map(([key,label])=><button key={key} type="button" aria-pressed={field===key}
          onClick={()=>setField(key)}><span>{label}</span><strong>{displayDecimal(bar[key],precision)}</strong></button>)}
        <button type="button" aria-label="手填价格" aria-pressed={field==="price"} onClick={()=>setField("price")}><Pencil size={16}/></button>
      </div>}
      {field==="price" && <Input aria-label="锚点价格" placeholder="输入锚点价格" inputMode="decimal" value={price} onChange={event=>setPrice(event.target.value)} />}
      {!single && <>
        <div className="anchor-points">{([0,1] as const).map(i=>{
          const point=points[i];
          return <button key={i} type="button" aria-label={"锚点 "+(i+1)} aria-pressed={anchor===i}
            disabled={i===1&&!points[0]} onClick={()=>choose(i)}>
            <span>{i?"终点":"起点"}<strong>{point?displayDecimal(point.price,precision):"待选"}</strong></span>
            <small>{point?displayLocalTime(point.start):i?"第二个锚点":"第一个锚点"}</small>
          </button>;
        })}</div>
        <div className="anchor-price">{line!==undefined?"最新收盘线值 · "+Number(line.toFixed(8)):hint}</div>
      </>}
      {view==="light"&&<ChartCredit/>}
    </div>
    <div className="anchor-actions mobile-sheet-actions">
      {single ? <Button type="button" variant="outline" onClick={close}>返回</Button> :
        <Button type="button" variant={line===undefined||pendingEdit?"default":"secondary"} disabled={!validPrice||invalidOrder}
          onClick={()=>setPoint(anchor)}>确认锚点 {anchor+1}</Button>}
      <Button type="button" disabled={!writable || (single ? !validPrice : line===undefined || line<=0 || pendingEdit)}
        onClick={()=>navigator.onLine && !document.hidden && (single ? apply([{start:bar.start,field,price:pointPrice}],candle.timeframe)
          : apply([...points],candle.timeframe))}>{single ? "使用此价格" : "使用这条线"}</Button>
    </div>
  </>;
}
