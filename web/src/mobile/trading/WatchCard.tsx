import {planPresentation} from "./planPresentation";
import { Bell, Radio, ChevronDown, ShieldCheck } from "lucide-react";
import { displayOffset, displayTime } from "../displayTime";
import { decimalPlaces, money, price } from "./format";
import { fresh, distanceSize, distanceUnit } from "./directOpenSizing";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import { watchTotals } from "./watchMath";
import type { Account, Plan } from "./trading";
import "./watch-card.css";

function recent(at?:number|null,ttl=15000) {
  return !!at && Date.now()>=at && Date.now()-at<ttl;
}
function elapsed(at:number){
  const seconds=Math.floor((Date.now()-at)/1000);
  return seconds>=0&&seconds<60?seconds+" 秒前":displayTime(at,true);
}
export function notificationStatus(account:Account) {
  const h=account.watch_health;
  return h?.notifications==="delivery_error"?"最近投递失败":h?.notifications==="phone_topic_missing"?"未配置":h?.notifications==="phone_delivery_disabled"?"已关闭":
    h?.notifications==="configured"&&recent(h.checked_at,90000)?"已配置 · 设备实收待核实":"投递状态待核实";
}
export function WatchHealth({account,stale}:{account:Account;stale:boolean}) {
  const s=account.snapshot,h=account.watch_health;
  const plans=account.plans.filter(p=>p.workflow?.running||p.workflow?.position_conflict||p.workflow?.watch_orders?.length);
  const bridge=!stale&&recent(s.captured_at)&&s.ea_online&&s.broker_online;
  const symbols=new Set(plans.flatMap(p=>p.approved_spec?.steps.map(v=>v.intent.symbol)??[]));
  const now=Date.now();
  const calendar=h?.market;
  const quotes=[...symbols].map(symbol=>{
    const session=calendar?.states[symbol];
    const phase=session?.until && session.until<=now?"waiting":session?.phase;
    const quote=s.quotes?.[symbol];
    const label=phase==="halted"?"券商限制待核对":!bridge?"报价待核实":phase==="closed"?"市场休市":fresh(quote,now)?"更新正常":
      (phase==="open"||phase==="expected")?"行情异常":"等待报价";
    return {symbol,label,at:quote?.observed_at};
  });
  const worker=recent(h?.worker);
  const interrupted=plans.some(p=>p.workflow?.interruption||p.workflow?.minute_backlog);
  const offline=!s.ea_online||!s.broker_online;
  const waiting=quotes.filter(q=>q.label!=="更新正常");
  const market=!!quotes.length&&!waiting.length&&!interrupted;
  const halted=waiting.some(q=>q.label==="券商限制待核对");
  const label=halted?"券商限制待核对":offline?"桥接离线":!bridge?"快照待核实":interrupted?"值守受阻":
    !quotes.length?"暂无值守品种":waiting.length===0?"更新正常":
    waiting.length===quotes.length&&waiting.every(q=>q.label==="市场休市")?"市场休市":
    waiting.some(q=>q.label==="行情异常")?"行情异常":
    waiting.every(q=>q.label==="等待报价")?"等待报价":"部分品种休市";
  const closed=label==="市场休市";
  const verified=bridge&&s.complete&&!account.unknown_commands?.length&&plans.every(p=>!p.workflow?.position_conflict&&p.workflow?.watch_reliable&&recent(p.workflow.watch_verified_at)&&!Number(p.workflow.in_flight_lots));
  const confirmed=bridge&&worker&&verified&&!account.page?.group_cursors?.watching;
  const ready=confirmed&&(market||closed);
  const headline=halted?"券商限制待核对":offline?"桥接离线":interrupted?"值守受阻":label==="行情异常"?"行情异常":
    !confirmed?"部分待核实":ready?(closed?"休市值守":"值守正常"):label;
  return <details className="watch-health">
    <summary className={ready?"trade-gain":""}><Radio size={17}/><b>OMS {headline}</b><span>{s.captured_at?elapsed(s.captured_at)+"快照":"暂无快照"}</span><ChevronDown size={15}/></summary>
    <div>账户桥接<span>{offline?"离线":bridge?"在线":"待核实"}</span></div>
    <div>执行进程<span>{worker?"巡检完成 · "+elapsed(h!.worker!):"尚未核实"}</span></div>
    <div>行情<span>{label}</span></div>
    <div>订单核对<span>{verified?"已加载计划已核对":"待核对"}</span></div>
    {!!waiting.length&&<section className="watch-quotes">
      {waiting.map(q=><small key={q.symbol}>{q.symbol} · {q.label} · {q.at?"最后报价 "+displayTime(q.at,true):"暂无报价"}</small>)}
      {waiting.some(q=>q.label==="等待报价")&&<small>
        {calendar?.calendar==="limited"?"节假日日历限流":calendar?.calendar==="current"?"未确认休市":"节假日日历不可用"}
        {calendar?.retry_at && calendar.retry_at>now?" · "+displayTime(calendar.retry_at,true)+" 后重试":""}
      </small>}
    </section>}
    <footer><Bell size={15}/>执行通知 · {notificationStatus(account)}</footer>
    <small>{displayOffset()} · 通道配置仅表示已设置，不能证明手机已收到通知。</small>
  </details>;
}

export function watchCurrent(plan:Plan,stale:boolean) {
  const w=plan.workflow;
  return !stale && !!w?.watch_reliable && !w.position_conflict && recent(w.watch_verified_at) && !w.reconnecting && w.freshness!=="stale";
}

export function WatchCard({account,plan,stale,detail=false,hero=false,compact=false}:{compact?:boolean;account:Account;plan:Plan;stale:boolean;detail?:boolean;hero?:boolean}) {
  const w=plan.workflow;
  if(!w?.watch_orders?.length||w.group==="ended")return null;
  const live=watchCurrent(plan,stale);
  return <span className="oms-ticket-card" data-hero={hero}>
    {["position","pending"].map(status=>{
      const rows=w.watch_orders!.filter(o=>o.status===status);
      if(!rows.length)return null;
      const symbol=rows[0].symbol, position=status==="position";
      const tick=account.snapshot.instruments?.find(i=>i.symbol===symbol)?.tick_size;
      const total=tick&&watchTotals(rows,decimalPlaces(tick));
      const pnl=summarizePnl(rows);
      const amount=pnl.missing?null:pnlDecimal(pnl.total);
      const quote=account.snapshot.quotes?.[symbol];
      const missing=rows.filter(o=>!(Number(o.sl)>0));
      return <span className="oms-ticket-block" key={status}>
        {!!missing.length&&<strong className="trade-loss">缺止损 {missing.length}/{rows.length} 票 · {total&&total.sl.missing} 手 · {missing.map(o=>"#"+o.ticket).join(" ")}</strong>}
        {!total||w.position_conflict?<span>归属、手数或保护待核对</span>:<>
          {hero&&<span className="watch-focus">

            <strong>{!live?"当前待核实":missing.length?"止损未全覆盖":new Set(rows.map(o=>Number(o.sl))).size>1?"止损均价 "+total.sl.value:"止损 "+total.sl.value}</strong>
            <span>{planPresentation(plan).detail}</span>
          </span>}
          <span className="plan-line"><span>{position?"持仓":"已挂"} {total.lots} 手 · {rows.length} 笔</span>
            {position&&<b className={amount==null?"":Number(amount)<0?"trade-loss":"trade-gain"}>{amount==null?"费用待核实":<>{Number(amount)>0?"+":""}{money(amount)}<span className={detail?"":"sr-only"}> {account.identity.currency}</span></>}</b>}</span>
          <span className="watch-prices"><span>{position?"入场":"挂单"}均价<b>{total.entry.value}</b></span>
            <span>止损均价<b>{missing.length?"未全覆盖":total.sl.value}</b></span>
            <span>止盈均价<b>{total.tp.value}</b></span></span>
          {(detail||missing.length>0||total.tp.count>0&&total.tp.count<rows.length)&&<span className="watch-proof"><ShieldCheck size={15}/>{live?"券商已核实":"上次快照"} · 止损 {total.sl.count}/{rows.length} 笔{total.tp.count>0&&total.tp.count<rows.length?" · 止盈覆盖 "+total.tp.covered+" / "+total.lots+" 手":""}</span>}
        </>}
        {!position&&w.touch_update?.target?.price&&<span>趋势线目标 {w.touch_update.target.price} · 以实挂为准</span>}
        {detail&&!hero&&!position&&rows.map(o=>{
          const buy=o.order_type==="buy_stop";
          const delta=(buy?Number(o.open_price)-Number(quote?.ask):Number(quote?.bid)-Number(o.open_price))/distanceSize(symbol);
          return <span key={o.ticket}>#{o.ticket} · {price(o.lots)} 手 @ {price(o.open_price)}
            {!position&&o.order_type.endsWith("_stop")&&live&&fresh(quote,Date.now())&&Number.isFinite(delta)&&
              (delta<=0?" · 到价，回执待核对":" · 距 "+(buy?"Ask ":"Bid ")+delta.toFixed(1)+" "+distanceUnit(symbol))}</span>;
        })}
      </span>;
    })}
    {(detail||(!compact&&!live)||!w.watch_orders.some(o=>o.status==="position"))&&<span className="watch-time">{live?"核实":"上次快照 · 当前待核实"} {w.watch_verified_at?elapsed(w.watch_verified_at):"—"}</span>}
  </span>;
}
