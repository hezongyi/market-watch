import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../../api";
import { displayTime } from "../displayTime";
import MobileSheet from "../MobileSheet";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { ExitLinePoint, ManagedExitTrigger } from "./trading";

type Bar = { start: number; end: number; source_confirmed: boolean; open: string; high: string; low: string; close: string };
type Props = { symbol: string; side: string; candle: NonNullable<ManagedExitTrigger["candle"]>;
  value: ExitLinePoint[]; single?: boolean; close(): void; apply(points: ExitLinePoint[]): void };

export default function ExitLinePicker({ symbol, side, candle, value, single=false, close, apply }: Props) {
  const [bars, setBars] = useState<Bar[]>([]);
  const [error, setError] = useState("");
  const [right, setRight] = useState(0);
  const [zoom, setZoom] = useState(36);
  const [selected, setSelected] = useState(0);
  const [points, setPoints] = useState<ExitLinePoint[]>(value);
  const [field, setField] = useState<ExitLinePoint["field"]>(side === "sell" ? "high" : "low");
  const [price, setPrice] = useState("");
  const canvas = useRef<HTMLCanvasElement>(null);
  const left = Math.max(0, right - zoom);
  const visible = bars.slice(left, right);
  const bar = bars[selected];

  useEffect(() => {
    const abort = new AbortController();
    const query = new URLSearchParams({timeframe:candle.timeframe, revision_id:candle.revision_id, count:"512"});
    api<{bars:Bar[]}>(`/market-data/composites/${encodeURIComponent(candle.composite_id)}/chart?${query}`, undefined, abort.signal)
      .then(page => {
        if (abort.signal.aborted) return;
        const confirmed = page.bars.filter(row => row.source_confirmed && row.end <= Date.now());
        setBars(confirmed);
        setRight(confirmed.length);
        setSelected(confirmed.length - 1);
        if (!confirmed.length) setError("暂无已确认 K 线");
      }).catch(err => { if (!abort.signal.aborted) setError(errorMessage(err)); });
    return () => abort.abort();
  }, [candle.composite_id, candle.revision_id, candle.timeframe]);

  useEffect(() => {
    const element = canvas.current;
    if (!element || !visible.length) return;
    const paint = () => {
      const ctx = element.getContext("2d");
      if (!ctx) return;
      const {width, height} = element.getBoundingClientRect();
      const dpr = window.devicePixelRatio;
      element.width = width * dpr;
      element.height = height * dpr;
      ctx.scale(dpr, dpr);
      const step = width / visible.length;
      const high = Math.max(...visible.map(row => +row.high));
      const low = Math.min(...visible.map(row => +row.low));
      const x = (index:number) => (index - left + .5) * step;
      const y = (amount:number) => 16 + (high - amount) / (high - low || 1) * (height - 32);
      ctx.strokeStyle = getComputedStyle(element).color;
      ctx.globalAlpha = .14;
      for (const fraction of [.25, .5, .75]) {
        ctx.beginPath();
        ctx.moveTo(0, height * fraction);
        ctx.lineTo(width, height * fraction);
        ctx.stroke();
      }
      ctx.globalAlpha = 1;
      visible.forEach((row, index) => {
        const center = x(index + left);
        ctx.fillStyle = +row.close >= +row.open ? "#24a889" : "#df6571";
        ctx.fillRect(center - .5, y(+row.high), 1, Math.max(1, y(+row.low) - y(+row.high)));
        ctx.fillRect(center - step * .29, Math.min(y(+row.open), y(+row.close)), step * .58,
          Math.max(1, Math.abs(y(+row.open) - y(+row.close))));
      });
      ctx.strokeStyle = "#5289f5";
      ctx.fillStyle = ctx.strokeStyle;
      const anchors = points.map(p => ({i:bars.findIndex(row => row.start === p.start), price:+p.price}));
      if (anchors.length === 2 && anchors.every(anchor => anchor.i >= 0)) {
        const [a,b] = anchors;
        const last = Math.max(a.i,b.i,right - 1);
        const endPrice = a.price + (b.price - a.price) * (last - a.i) / (b.i - a.i);
        ctx.beginPath();
        ctx.moveTo(x(Math.min(a.i,b.i)), y(a.i < b.i ? a.price : b.price));
        ctx.lineTo(x(last), y(endPrice));
        ctx.stroke();
      }
      for (const anchor of anchors) {
        ctx.beginPath();
        ctx.arc(x(anchor.i), y(anchor.price), 4, 0, 2 * Math.PI);
        ctx.fill();
      }
      ctx.setLineDash([3,3]);
      ctx.beginPath();
      ctx.moveTo(x(selected),0);
      ctx.lineTo(x(selected),height);
      ctx.stroke();
    };
    paint();
    const observer = new ResizeObserver(paint);
    observer.observe(element);
    return () => observer.disconnect();
  }, [bars, left, points, right, selected, visible]);

  const pointPrice = bar && (field === "price" ? price : String(bar[field]));
  function setPoint(index: number) {
    if (!bar || !pointPrice || !(Number(pointPrice) > 0)
        || points.some((point, i) => i !== index && point.start === bar.start)) return;
    const next = [...points];
    next[index] = {start:bar.start, field, price:pointPrice};
    setPoints(next);
  }

  return <MobileSheet title={`${symbol} · ${candle.timeframe} ${single ? "图表取价" : "趋势线"}`} className="exit-line-picker" fullHeight close={close}>
      <div className="exit-line-controls">
        {error ? <p role="alert">{error}</p> : !bar ? <p>读取确认行情…</p> : <>
          <canvas ref={canvas} data-base-ui-swipe-ignore aria-label="确认 K 线图，触摸选择 K 线" onPointerDown={event => {
            const rect = event.currentTarget.getBoundingClientRect();
            const index = Math.floor((event.clientX - rect.left) / rect.width * visible.length);
            setSelected(left + Math.max(0, Math.min(visible.length - 1, index)));
          }} />
          <div className="trading-field-pair">
            <label>查看区间<Input type="range" min={Math.min(bars.length, zoom)} max={bars.length} value={right}
              onChange={event => {const end = +event.target.value; setRight(end); setSelected(end - 1);}} /></label>
            <MobileSelect label="显示 K 线数" value={String(zoom)} items={[18,36,72].map(n=>({value:String(n),label:String(n)}))}
              onChange={value => {setZoom(+value); setRight(current => Math.max(current,Math.min(bars.length,+value)));}} />
          </div>
          <label>选中 K 线<Input type="range" min={left} max={right-1} value={Math.max(left, selected)}
            onChange={event => setSelected(+event.target.value)} /></label>
          <p>{displayTime(bar.start)} · 开 {bar.open} · 高 {bar.high} · 低 {bar.low} · 收 {bar.close}</p>
          <MobileSelect label={single ? "取价方式" : "锚点取价"} value={field} onChange={value=>setField(value as ExitLinePoint["field"])}
            items={[{value:"open",label:"开盘价"}, {value:"high",label:"最高价"}, {value:"low",label:"最低价"}, {value:"close",label:"收盘价"}, {value:"price",label:"手填价格"}]} />
          {field === "price" && <Input aria-label="锚点价格" inputMode="decimal" value={price} onChange={event=>setPrice(event.target.value)} />}
          {single ? <p>选中价格 · {pointPrice}</p> : <>
          <div className="trading-field-pair">
            <Button variant="outline" type="button" onClick={()=>setPoint(0)}>{points[0] ? "重选起点" : "设为起点"}</Button>
            <Button variant="outline" type="button" disabled={!points[0]} onClick={()=>setPoint(1)}>{points[1] ? "重选终点" : "设为终点"}</Button>
          </div>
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
