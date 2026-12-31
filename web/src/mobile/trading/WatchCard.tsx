import { displayTime } from "../displayTime";
import { decimalPlaces, money } from "./format";
import { fresh, distanceSize, distanceUnit } from "./directOpenSizing";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import { watchTotals } from "./watchMath";
import type { Account, Plan } from "./trading";
import "./watch-card.css";

function recent(at?:number|null,ttl=15000) {
  return !!at && Date.now()>=at && Date.now()-at<ttl;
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
  const missing=[...symbols].filter(v=>!fresh(s.quotes?.[v],Date.now()));
  const worker=recent(h?.worker);
  const market=!!symbols.size&&!missing.length&&plans.every(p=>!p.workflow?.interruption&&!p.workflow?.minute_backlog);
  const verified=bridge&&s.complete&&!account.unknown_commands?.length&&plans.every(p=>!p.workflow?.position_conflict&&p.workflow?.watch_reliable&&recent(p.workflow.watch_verified_at)&&!Number(p.workflow.in_flight_lots));
  return <details className="watch-health"><summary>OMS · {bridge&&worker&&market&&verified&&!account.page?.group_cursors?.watching?"已核实":"部分待核实"} · {s.captured_at?displayTime(s.captured_at,true):"暂无快照"}</summary>
    <div>账户桥接 · {bridge?"在线":"待核实"}</div>
    <div>执行巡检 · {worker?displayTime(h!.worker!,true):"尚未核实"}</div>
    <div>行情 · {market?"报价有效":missing.join(" ")+" 待核实"}</div>
    <div>券商订单 · {verified?"已加载计划已核对":"待核对"}</div>
    <div>外部通知 · {notificationStatus(account)}</div></details>;
}

export function WatchCard({account,plan,stale,detail=false}:{account:Account;plan:Plan;stale:boolean;detail?:boolean}) {
  const w=plan.workflow;
  if(!w?.watch_orders?.length||w.group==="ended")return null;
  const live=!stale&&!w.position_conflict&&w.watch_reliable&&recent(w.watch_verified_at)&&!w.reconnecting;
  return <span className="oms-ticket-card">
    {["position","pending"].map(status=>{
      const rows=w.watch_orders!.filter(o=>o.status===status);
      if(!rows.length)return null;
      const symbol=rows[0].symbol, position=status==="position";
      const tick=account.snapshot.instruments?.find(i=>i.symbol===symbol)?.tick_size;
      const total=tick&&watchTotals(rows,decimalPlaces(tick));
      const pnl=summarizePnl(rows);
      const quote=account.snapshot.quotes?.[symbol];
      const missing=rows.filter(o=>!(Number(o.sl)>0));
      return <span className="oms-ticket-block" key={status}>
        {!!missing.length&&<strong className="trade-loss">缺止损 {missing.length}/{rows.length} 票 · {total&&total.sl.missing} 手 · {missing.map(o=>"#"+o.ticket).join(" ")}</strong>}
        {!total||w.position_conflict?<span>归属、手数或保护待核对</span>:<>
          <span className="plan-line"><b>{position?"持仓":"已挂"} {total.lots} 手 · {rows.length} 票</b>
            {position&&<b>净额 {pnl.missing?"费用待核实":money(pnlDecimal(pnl.total))+" "+account.identity.currency}</b>}</span>
          <span className="watch-prices"><span>{position?"入场":"挂单"}均价<b>{total.entry.value}</b></span>
            <span>止损均价<b>{missing.length?"未全覆盖":total.sl.value}</b></span>
            <span>止盈均价<b>{total.tp.value}</b></span></span>
          <span>止损 {total.sl.count}/{rows.length} 票{total.tp.count>0&&total.tp.count<rows.length?" · 止盈覆盖 "+total.tp.covered+" / "+total.lots+" 手":""}</span>
        </>}
        {!position&&w.touch_update?.target?.price&&<span>趋势线目标 {w.touch_update.target.price} · 以实挂为准</span>}
        {detail&&rows.map(o=>{
          const buy=o.order_type==="buy_stop";
          const delta=(buy?Number(o.open_price)-Number(quote?.ask):Number(quote?.bid)-Number(o.open_price))/distanceSize(symbol);
          return <span key={o.ticket}>#{o.ticket} · {o.lots} 手 @ {o.open_price} · SL {o.sl} · TP {Number(o.tp)?o.tp:"—"}
            {!position&&o.order_type.endsWith("_stop")&&live&&fresh(quote,Date.now())&&Number.isFinite(delta)&&
              (delta<=0?" · 到价，回执待核对":" · 距 "+(buy?"Ask ":"Bid ")+delta.toFixed(1)+" "+distanceUnit(symbol))}</span>;
        })}
      </span>;
    })}
    <span>{live?"核实于":"上次快照 · 当前待核实"} {w.watch_verified_at?displayTime(w.watch_verified_at,true):"—"}</span>
  </span>;
}
