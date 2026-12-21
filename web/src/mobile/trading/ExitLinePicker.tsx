import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../../api";
import { displayTime } from "../displayTime";
import MobileSheet from "../MobileSheet";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { ExitLinePoint, CaptureSource } from "./trading";

import PlanCandleChart, { type PlanBar as Bar } from "./PlanCandleChart";
type Props = { symbol: string; side: string; candle: CaptureSource & { timeframe:string };
  value: ExitLinePoint[]; single?: boolean; close(): void; apply(points: ExitLinePoint[]): void };

export default function ExitLinePicker({ symbol, side, candle, value, single=false, close, apply }: Props) {
  const [bars, setBars] = useState<Bar[]>([]);
  const [error, setError] = useState("");
  const [anchor,setAnchor]=useState<0|1>(0);
  const repeat=useRef<number|undefined>(undefined);
  const stop=()=>window.clearInterval(repeat.current);
  useEffect(()=>stop,[]);
  const [selected, setSelected] = useState(0);
  const [points, setPoints] = useState<ExitLinePoint[]>(value);
  const [field, setField] = useState<ExitLinePoint["field"]>(side === "sell" ? "high" : "low");
  const [price, setPrice] = useState("");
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
    setPoints(next);
    if(!index && !points[1]){setAnchor(1);move(1);}
  }

  return <MobileSheet title={`${symbol} · ${candle.timeframe} ${single ? "图表取价" : "趋势线"}`} className="exit-line-picker" fullHeight close={close}>
      <div className="exit-line-controls">
        {error ? <p role="alert">{error}</p> : !bar ? <p>读取确认行情…</p> : <>
          <PlanCandleChart symbol={symbol} timeframe={candle.timeframe} bars={bars} selected={selected} points={points}/>
          {!single && <div className="trading-field-pair">{([0,1] as const).map(i=>
            <Button key={i} variant={anchor===i?"default":"outline"} disabled={i===1&&!points[0]} onClick={()=>choose(i)}>锚点 {i+1}</Button>)}</div>}
          <div className="trading-field-pair">{[-1,1].map(delta=>
            <Button key={delta} type="button" variant="outline" disabled={!bars[selected+delta]}
              onPointerDown={event=>{stop();event.currentTarget.setPointerCapture(event.pointerId);
                repeat.current=window.setInterval(()=>move(delta),240);}}
              onPointerCancel={stop} onPointerUp={stop} onLostPointerCapture={stop}
              onClick={()=>move(delta)}>{delta<0?"上一根":"下一根"}</Button>)}</div>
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
        <Button type="button" disabled={single ? !bar || !(Number(pointPrice) > 0) || !!error : points.length !== 2 || !!error}
          onClick={()=>single ? apply([{start:bar!.start,field,price:pointPrice!}])
            : apply([...points].sort((a,b)=>a.start-b.start))}>{single ? "使用此价格" : "使用这条线"}</Button>
      </div>
  </MobileSheet>;
}
