import {useEffect, useState} from "react";
import {Check, ChevronDown, ChevronLeft, ChevronRight, Info} from "lucide-react";
import {api, errorMessage} from "../../api";
import MobileSheet from "../MobileSheet";
import {Button} from "../components/ui/button";
import {ToggleGroup, ToggleGroupItem} from "../components/ui/toggle-group";
import {money} from "./format";
import {pnlUnits, pnlDecimal} from "./orderPnl";

export type MonthlySelection = {year:number; month:number; mode:"equity"|"realized"};
type Month = {month:number; future:boolean; equity:string|null; realized:string|null; estimated:boolean;
  reason:string|null; source_pl:boolean; count:number; unknown_count:number; as_of:number|null};
type Data = {year:number; years:number[]; currency:string; time_basis:string; as_of:number; months:Month[]};
// Session-local display cache: account/year isolation, never mix account totals on refresh.
const cache = new Map<string,Data>();
function savedYear(accountId:string) {try {const n=Number(localStorage.getItem("mw-monthly-year:"+accountId));return n>=1900&&n<=9998?n:undefined;}catch{return undefined;}}
const signed=(value:string)=>{const n=pnlUnits(value);return (n!=null&&n>0n?"+":"")+money(value);};

export default function MonthlyPnl({accountId, currency, active, refresh, hour, select}:{
  accountId:string; currency:string; active:boolean; refresh:number; hour:number; select(value:MonthlySelection):void;
}) {
  const [year,setYear]=useState<number|undefined>(()=>savedYear(accountId));
  const [mode,setMode]=useState<"equity"|"realized">("equity"), [sheet,setSheet]=useState<"info"|"year">();
  const [error,setError]=useState(""), [retry,setRetry]=useState(0), [,redraw]=useState(0);
  const key=accountId+":"+(year??"default"), result=cache.get(key);
  useEffect(()=>{
    if(!active)return;
    const controller=new AbortController();setError("");
    const q=new URLSearchParams({account_id:accountId});if(year)q.set("year",String(year));
    void api<Data>("/trading/equity/monthly?"+q,undefined,controller.signal).then(data=>{
      if(controller.signal.aborted)return;
      cache.set(key,data);cache.set(accountId+":"+data.year,data);redraw(n=>n+1);
    }).catch(e=>{if(!controller.signal.aborted)setError(errorMessage(e));});
    return()=>controller.abort();
  },[active,accountId,year,key,refresh,hour,retry]);
  const months=result?.months??[];
  const valid=months.filter(m=>!m.future&&m[mode]!=null);
  const total=valid.reduce((sum,m)=>sum+(pnlUnits(m[mode]??undefined)??0n),0n);
  const partial=months.some(m=>!m.future&&m[mode]==null);
  // Rank magnitudes into shared annual buckets so one outlier does not flatten
  // every other month into the same pale color. Equal values keep equal levels.
  const magnitudes=[...new Set(valid.map(m=>Math.abs(Number(m[mode]))).filter(n=>n>0))].sort((a,b)=>a-b);
  const levelFor=(value:number|null) => {
    if(value==null||value===0||!magnitudes.length)return 0;
    const rank=magnitudes.indexOf(Math.abs(value))+1;
    return Math.min(3,Math.ceil(rank*3/magnitudes.length));
  };
  const current=new Date(result?.as_of??Date.now());
  const displayYear=result?.year??year??current.getUTCFullYear();
  const availableYears=[...new Set(result?.years??[])].sort((a,b)=>a-b);
  const olderYear=availableYears.filter(value=>value<displayYear).at(-1);
  const newerYear=availableYears.find(value=>value>displayYear);
  const latestAsOf=mode==="equity"?Math.max(...valid.map(m=>m.as_of??0),0):0;
  const sourcePL=mode==="realized"&&months.some(m=>m.source_pl);
  function chooseYear(value:number){setYear(value);setSheet(undefined);try{localStorage.setItem("mw-monthly-year:"+accountId,String(value));}catch{/* preference only */}}
  return <section className="monthly-pnl equity-history" aria-label="月度盈亏">
    <header><h2><button className="equity-legend-trigger" type="button" aria-label="月度盈亏计算说明" aria-haspopup="dialog" onClick={()=>setSheet("info")}>月度盈亏 <Info size={15} aria-hidden="true"/></button></h2>
      <div className="monthly-year-control" aria-label="盈亏年度">
        <button className="monthly-year-step" type="button" aria-label="上一年度" disabled={olderYear===undefined} onClick={()=>olderYear!==undefined&&chooseYear(olderYear)}><ChevronLeft size={18} aria-hidden="true"/></button>
        <button className="monthly-year" type="button" aria-haspopup="dialog" aria-label={`选择盈亏年度，当前为 ${displayYear} 年`} onClick={()=>setSheet("year")}>
          {displayYear} 年 <ChevronDown size={14} aria-hidden="true"/>
        </button>
        <button className="monthly-year-step" type="button" aria-label="下一年度" disabled={newerYear===undefined} onClick={()=>newerYear!==undefined&&chooseYear(newerYear)}><ChevronRight size={18} aria-hidden="true"/></button>
      </div></header>
    <ToggleGroup className="monthly-modes" value={[mode]} onValueChange={values=>{if(values[0]==="equity"||values[0]==="realized")setMode(values[0]);}} aria-label="盈亏口径">
      <ToggleGroupItem value="equity">权益盈亏</ToggleGroupItem><ToggleGroupItem value="realized">已实现</ToggleGroupItem>
    </ToggleGroup>
    <strong className="monthly-total" data-pnl={total<0n?"loss":total>0n?"gain":undefined}>{valid.length?signed(pnlDecimal(total)):"待统计"}</strong>
    <p className="monthly-caption">{partial?"已知月份合计":result?.year===current.getUTCFullYear()?"年内累计":"全年累计"} · {currency}{sourcePL?" · 含原表 PL":""}{latestAsOf&&result?.year===current.getUTCFullYear()?" · 截至 "+new Date(latestAsOf).toISOString().slice(5,16).replace("T"," "):""}</p>
    {error&&<p className="mobile-inline-error" role="alert">读取失败，保留上次数据。<Button variant="ghost" onClick={()=>setRetry(n=>n+1)}>重试</Button><span className="sr-only">{error}</span></p>}
    <div className="monthly-grid">{(months.length?months:Array.from({length:12},(_,i)=>({month:i+1,future:false,equity:null,realized:null,estimated:false,reason:null,source_pl:false,count:0,unknown_count:0,as_of:null}))).map(m=>{
      const value=m[mode], n=value==null?null:Number(value), isCurrent=result?.year===current.getUTCFullYear()&&m.month===current.getUTCMonth()+1;
      const state=m.future?"future":value==null?"missing":n===0&&m.count===0?"no-trades":n===0?"zero":n!>0?"gain":"loss";
      return <button type="button" key={m.month} className="monthly-cell" disabled={!result||m.future||value==null} data-pnl={n!=null&&n>0?"gain":n!=null&&n<0?"loss":undefined}
        data-current={isCurrent||undefined} data-state={state} data-level={levelFor(n)}
        title={value==null&&!m.future?(mode==="equity"?m.reason??"缺少权益估值":"费用或成交时间不完整"):undefined}
        aria-label={`${result?.year??year??""}年${m.month}月 ${m.future?"尚未开始":value==null?m.unknown_count?"费用或日期不完整":"缺少完整数据":state==="no-trades"?"无平仓记录":signed(value)}${mode==="equity"&&m.estimated?"，估算":""}`}
        onClick={()=>result&&select({year:result.year,month:m.month,mode})}>
        <span className="monthly-cell-head"><span>{m.month}月{isCurrent&&<i className="monthly-current-dot" aria-label="本月"/>}</span></span>
        <b>{m.future||value==null?"—":state==="no-trades"?"无平仓":signed(value)}</b>
      </button>;
    })}</div>

    <div className="monthly-scale" aria-label="颜色由浅到深表示年度内盈亏幅度由小到大"><span>亏损</span>{[3,2,1].map(level=><i key={"loss"+level} data-tone="loss" data-level={level}/>)}<span className="monthly-scale-gap"/>{[1,2,3].map(level=><i key={"gain"+level} data-tone="gain" data-level={level}/>)}<span>盈利</span></div>
    <MobileSheet title={sheet==="year"?"选择盈亏年度":"月度盈亏计算说明"} open={!!sheet} close={()=>setSheet(undefined)}>
      {sheet==="year"?<div className="equity-year-list">{result?.years.map(y=><button type="button" key={y} aria-pressed={y===result.year} onClick={()=>chooseYear(y)}><span>{y} 年</span>{y===result.year&&<Check size={18}/>}</button>)??<p>暂无年度数据</p>}</div>:<dl className="equity-legend">
        <div><dt>权益盈亏</dt><dd>月末权益减月初权益，再剔除同期净入金和非交易调账。包括跨月持仓的浮盈亏变化。本月截至最新有效快照。月界采样偏差或历史重算属于估算，可能与券商最终结单不同。</dd></div>
        {mode==="equity"&&valid.some(m=>m.estimated)&&<div><dt>本年度估算月份</dt><dd>{valid.filter(m=>m.estimated).map(m=>m.month+"月").join("、")}。估算属性保留在月份的无障碍说明中。</dd></div>}
        <div><dt>色阶与标记</dt><dd>红绿各三级，按所选年度内金额绝对值排序，深色表示较大幅度；月份后的小圆点表示本月。— 表示暂无可靠数据或月份尚未开始，不等于零，缺失月份不计入合计。</dd></div>
        <div><dt>已实现</dt><dd>按平仓时间汇总利润、佣金、隔夜利息及已知税费；部分平仓分别计入。手工订单簿仅有 PL 时保留原表口径，不补造费用。仅反映当前已留存的记录。</dd></div>
        <div><dt>日期与缺失</dt><dd>{result?.time_basis==="broker_native"?"券商时区未核实，已实现按原始券商日期归月，暂不计算权益盈亏。":"按 UTC 月界统计。"}缺少月界估值、费用或资金依据时显示缺数据，合计只统计已知月份。</dd></div>
        <div><dt>查看订单</dt><dd>点击权益月份查看当月持有或平仓的相关订单；已实现只看当月平仓。历史列表金额仍是整笔已实现盈亏，不代表订单在所选月的贡献。年度选择仅影响本卡片。</dd></div>
      </dl>}
    </MobileSheet>
  </section>;
}
