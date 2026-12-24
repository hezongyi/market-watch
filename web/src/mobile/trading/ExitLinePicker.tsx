import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../../api";
import { displayTime } from "../displayTime";
import MobileSheet from "../MobileSheet";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { ExitLinePoint, CaptureSource } from "./trading";

import PlanCandleChart, { trendAt, type PlanBar as Bar } from "./PlanCandleChart";
type Props = { symbol: string; side: string; candle: CaptureSource & { timeframe:string };
  value: ExitLinePoint[]; single?: boolean; close(): void; frames?: string[]; apply(points: ExitLinePoint[], timeframe:string): void };

export default function ExitLinePicker(props: Props) {
  const {symbol, single, close, candle, frames=["H4","D1"]} = props;
  const [frame, setFrame] = useState(candle.timeframe);
  const drafts = useRef<Record<string,ExitLinePoint[]>>({[candle.timeframe]:props.value});
  const [full,setFull] = useState(true);
  return <MobileSheet title={`${symbol} · ${frame} ${single ? "图表取价" : "趋势线"}`} className="exit-line-picker" fullHeight close={close}>
    <div className="anchor-toolbar">
      <div role="group" aria-label="图表周期">
        {frames.map(v=><button key={v} type="button" aria-pressed={v===frame} onClick={()=>setFrame(v)}>{v}</button>)}
      </div>
      <button type="button" onClick={()=>setFull(!full)}>{full?"简洁图":"完整图"}</button>
    </div>
    <PickerSession key={frame} {...props} candle={{...candle,timeframe:frame}}
      value={drafts.current[frame]??[]} remember={points=>{drafts.current[frame]=points;}}
      full={full} fallback={()=>setFull(false)}/>
  </MobileSheet>;
}

function PickerSession({ symbol, side, candle, value, single=false, close, apply, remember, full, fallback }:
  Props & {remember(points:ExitLinePoint[]):void; full:boolean; fallback():void}) {
  const [bars, setBars] = useState<Bar[]>([]);
  const [error, setError] = useState("");
  const [anchor,setAnchor]=useState<0|1>(0);
  const repeat=useRef<number|undefined>(undefined);
  const repeated=useRef(false);
  const [loading,setLoading]=useState(false);
  const [notice,setNotice]=useState("");
  const stop=()=>window.clearInterval(repeat.current);
  useEffect(()=>stop,[]);
  const [selected, setSelected] = useState(0);
  const [points, setPoints] = useState<ExitLinePoint[]>(value);
  const [field, setField] = useState<ExitLinePoint["field"]>(value[0]?.field ?? (side === "sell" ? "high" : "low"));
  const [price, setPrice] = useState(value[0]?.price ?? "");
  const bar = bars[selected];

  useEffect(() => {
    const abort = new AbortController();
    const query = new URLSearchParams({timeframe:candle.timeframe, revision_id:candle.revision_id, count:"512"});
    const load=async()=>{
      const rows:Bar[]=[];
      let before=Date.now();
      do {
        query.set("before",String(before));
        const page=await api<{bars:Bar[]}>(`/market-data/composites/${encodeURIComponent(candle.composite_id)}/chart?${query}`,undefined,abort.signal);
        if(abort.signal.aborted)return;
        const confirmed=page.bars.filter(row=>row.complete!==false && row.source_confirmed && row.end<=before);
        if(!confirmed.length)break;
        rows.unshift(...confirmed);
        before=confirmed[0].start;
      } while(value.length && before>value[0].start);
      if(!rows.length){setError("暂无已确认 K 线");return;}
      setBars(rows);
      const index=rows.findIndex(row=>row.start===value[0]?.start);
      setSelected(index>=0?index:Math.max(0,rows.length-2));
    };
    void load().catch(err=>{if(!abort.signal.aborted)setError(errorMessage(err));});
    return () => abort.abort();
  }, [candle.composite_id, candle.revision_id, candle.timeframe]);

  async function older() {
    if(loading || !bars.length)return;
    setLoading(true);
    const before=bars[0].start;
    const query=new URLSearchParams({timeframe:candle.timeframe, revision_id:candle.revision_id,
      count:"512",before:String(before)});
    try {
      const page=await api<{bars:Bar[]}>(`/market-data/composites/${encodeURIComponent(candle.composite_id)}/chart?${query}`);
      const earlier=page.bars.filter(b=>b.source_confirmed && b.complete!==false && b.end<=before);
      if(!earlier.length){setNotice("已到最早确认柱");return;}
      setBars([...earlier,...bars]);
      setSelected(i=>i+earlier.length);
      setNotice("");
    } catch(reason){setNotice(errorMessage(reason));}
    finally {setLoading(false);}
  }
  const matches = points.every(point=>{
    const row=bars.find(item=>item.start===point.start);
    return row && (point.field==="price" || Number(row[point.field])===Number(point.price));
  });
  const line=matches ? trendAt(bars,points,bars.length-1) : undefined;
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
    if (!bar || !pointPrice || !(Number(pointPrice) > 0)
        || points.some((point, i) => i !== index && point.start === bar.start)) return;
    const next = [...points];
    next[index] = {start:bar.start, field, price:pointPrice};
    setPoints(next);remember(next);
    if(!index && !points[1]){setAnchor(1);move(1);}
  }

  return <>
      {bar && !error && <PlanCandleChart full={full} fallback={fallback} key={bars[0].start} symbol={symbol} timeframe={candle.timeframe} bars={bars} selected={selected} points={matches?points:[]}/>}
      {!single && bar && <small className="anchor-price">{!matches ? "行情已变化，请重新确认锚点" :
        line!==undefined ? "最新收盘线值 · "+Number(line.toFixed(8)) : "请选择锚点 "+(anchor+1)}</small>}
      <div className="exit-line-controls">
        {error ? <p role="alert">{error}</p> : !bar ? <p>读取确认行情…</p> : <>
          {!single && <div className="trading-field-pair">{([0,1] as const).map(i=>
            <Button key={i} variant={anchor===i?"default":"outline"} disabled={i===1&&!points[0]} onClick={()=>choose(i)}>锚点 {i+1}</Button>)}</div>}
          <div className="trading-field-pair">{[-1,1].map(delta=>
            <Button key={delta} type="button" variant="outline" disabled={!bars[selected+delta]}
              onPointerDown={event=>{stop();repeated.current=false;event.currentTarget.setPointerCapture(event.pointerId);
                repeat.current=window.setInterval(()=>{repeated.current=true;move(delta);},240);}}
              onPointerCancel={stop} onPointerUp={stop} onLostPointerCapture={stop}
              onClick={event=>{if(!event.detail || !repeated.current)move(delta);}}>{delta<0?"上一根":"下一根"}</Button>)}</div>
          {selected===0 && <Button variant="outline" disabled={loading} onClick={()=>void older()}>{loading?"正在读取…":"加载更早 K 线"}</Button>}
          {notice && <small>{notice}</small>}
          <Input aria-label="选中 K 线" type="range" min={0} max={bars.length-1} value={selected}
            onChange={event=>setSelected(+event.target.value)} />
          <p>{displayTime(bar.start)} · 开 {bar.open} · 高 {bar.high} · 低 {bar.low} · 收 {bar.close}</p>
          <MobileSelect label={single ? "取价方式" : "锚点取价"} value={field} onChange={value=>setField(value as ExitLinePoint["field"])}
            items={[{value:"open",label:"开盘价"}, {value:"high",label:"最高价"}, {value:"low",label:"最低价"}, {value:"close",label:"收盘价"}, {value:"price",label:"手填价格"}]} />
          {field === "price" && <Input aria-label="锚点价格" inputMode="decimal" value={price} onChange={event=>setPrice(event.target.value)} />}
          {single ? <p>选中价格 · {pointPrice}</p> : <>
          <Button type="button" variant="outline" disabled={!(Number(pointPrice)>0) ||
            (anchor===1? !points[0] || bar.start<=points[0].start : !!points[1] && bar.start>=points[1].start)}
            onClick={()=>setPoint(anchor)}>确认锚点 {anchor+1}</Button>

          {points.map((point,index)=><small key={index}>{index ? "终点" : "起点"} · {displayTime(point.start)} · {point.price}</small>)}
          </>}
        </>}
      </div>
      <div className="trading-field-pair mobile-sheet-actions">
        <Button type="button" variant="outline" onClick={close}>返回</Button>
        <Button type="button" disabled={single ? !bar || !(Number(pointPrice) > 0) || !!error : line===undefined || line<=0 || !!error}
          onClick={()=>single ? apply([{start:bar!.start,field,price:pointPrice!}],candle.timeframe)
            : apply([...points].sort((a,b)=>a.start-b.start),candle.timeframe)}>{single ? "使用此价格" : "使用这条线"}</Button>
      </div>
  </>;
}
