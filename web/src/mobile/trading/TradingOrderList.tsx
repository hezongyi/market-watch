import { ChevronRight, ShieldCheck } from "lucide-react";
import { Button } from "../components/ui/button";
import { netProfit, pnlDecimal, summarizePnl } from "./orderPnl";
import { decimalPlaces, displayDecimal, money, price } from "./format";
import { orderTypes, plansForTicket, type Account, type Order, type Plan } from "./trading";
type Snapshot = Account["snapshot"];

const side = (order: Order) => order.order_type.startsWith("buy") ? "buy" : "sell";
const orderType = (order: Order) => orderTypes.find(t => t.value === order.order_type)?.label || order.order_type;
const protection = (value: string) => Number(value) === 0 ? "未设" : price(value);
const timeLabel = (order: Order) => ({ position: "开仓", pending: "挂单", closed: "平仓", cancelled: "撤单" })[order.status];

export function Profit({ value }: { value?: string | null }) {
  if (value == null) return <>未知</>;
  const amount = money(value);
  const sign = amount === "0.00" ? 0 : Math.sign(Number(value));
  return <span className={sign > 0 ? "trade-gain" : sign < 0 ? "trade-loss" : undefined}>{sign > 0 && "+"}{amount}</span>;
}

function PositionPrices({ order, quote, tickSize }: {
  order: Order; quote?: NonNullable<Snapshot["quotes"]>[string]; tickSize?: string;
}) {
  const valuation = order.valuation;
  const latest = valuation && (!quote || valuation.observed_at > quote.observed_at) ? valuation : quote;
  const current = side(order) === "buy" ? latest?.bid : latest?.ask;
  const places = Math.max(decimalPlaces(tickSize ?? valuation?.tick_size), decimalPlaces(order.open_price), decimalPlaces(current));
  return <span className="order-prices">
    <span><span className="sr-only">入场价 </span>{displayDecimal(order.open_price, places)}</span>
    <span aria-hidden="true">→</span>
    <span><span className="sr-only">当前价 </span>{current ? displayDecimal(current, places) : "—"}</span>
  </span>;
}

type OrderListProps = { orders: Order[]; snapshot: Snapshot; plans?: Plan[]; onSelect(order: Order): void };

function PositionSummary({ positions, complete, outdated, onOpen }: {
  positions: Order[]; complete: boolean; outdated: boolean; onOpen(): void;
}) {
  const { total, gain, loss, missing } = summarizePnl(positions);
  const known = positions.length > missing;
  const gross = gain - loss;
  const split = known && gross > 0n && !missing && complete;
  return <section className="position-summary" aria-label="持仓盈亏汇总">
    <Button type="button" variant="plain" className="position-summary-open" aria-label="查看盈亏分布" onClick={onOpen}>
    <div className="position-total">
      <span>{!known || (complete && !missing) ? "持仓净浮盈亏" : "已知净浮盈亏"}</span>
      <strong>{known ? <Profit value={pnlDecimal(total)} /> : "待补齐"}</strong>
    </div>
    {split && <>
      <div className="position-ratio" aria-hidden="true">
        <i style={{width: Number(gain * 10000n / gross) / 100 + "%"}} />
      </div>
      <div className="position-breakdown">
        <span>盈利 <Profit value={pnlDecimal(gain)} /></span>
        <span>亏损 <Profit value={pnlDecimal(loss)} /></span>
      </div>
    </>}
    {(!complete || (known && missing > 0) || outdated) && <small>
      {[!complete && "快照不完整", known && missing > 0 && `${missing} 笔盈亏未知，未计入合计`,
        outdated && "数据待更新"].filter(Boolean).join(" · ")}
    </small>}
    </Button>
  </section>;
}

export function TradingOrderList({ orders, snapshot, plans, complete, partial, outdated, onSelect, onOpenPnl }:
  OrderListProps & { complete: boolean; partial: boolean; outdated: boolean; onOpenPnl(): void }) {
  const positions = orders.filter(order => order.status === "position");
  const pending = orders.filter(order => order.status === "pending");
  function group(title: string, metric: string, rows: Order[]) {
    if (!rows.length) return null;
    return <section data-trading-group={rows === positions ? "position" : "pending"}>
      <h3 className="trading-order-heading">
        <span>{title} <span className="order-count">{rows.length}{partial && "+"}</span></span>
        <small>{metric}</small>
      </h3>
      <OrderRows orders={rows} snapshot={snapshot} plans={plans} onSelect={onSelect} />
    </section>;
  }
  return <>
    {!!positions.length && <PositionSummary positions={positions} complete={complete} outdated={outdated} onOpen={onOpenPnl} />}
    {group("持仓", "净浮盈亏", positions)}
    {group("挂单", "挂单价", pending)}
  </>;
}

function OrderRows({ orders, snapshot, plans = [], onSelect }: OrderListProps) {
  return <div className="trading-order-list">{orders.map(order => {
    const rule = snapshot.instruments?.find(item => item.symbol === order.symbol);
    const position = order.status === "position";
    const pending = order.status === "pending";
    return <button className="trading-order-row" type="button" aria-haspopup="dialog"
      key={JSON.stringify([order.ticket, order.status, order.lots, order.broker_time])} onClick={() => onSelect(order)}>
      <span className="order-line">
        <span className="order-identity"><strong>{order.symbol}</strong>
          <small data-side={side(order)}>{side(order)} {displayDecimal(order.lots, decimalPlaces(rule?.lot_step ?? "0.01"))}</small>
          {order.position?.manager_plan_id ? <ShieldCheck size={15} color="var(--accent)" aria-label="计划托管中"/> :
          plansForTicket(plans, order.ticket).map(plan => <small className="order-plan-link" key={plan.id}>计划 · {plan.spec.title}</small>)}</span>
        <b>{pending ? price(order.open_price) : order.status === "cancelled" ? "已撤单" :
          <Profit value={netProfit(order)} />}</b>
      </span>
      {position ? <PositionPrices order={order} quote={snapshot.quotes?.[order.symbol]} tickSize={rule?.tick_size} /> :
        <span className="order-secondary">{pending ? orderType(order) : `${timeLabel(order)} ${order.broker_time || "时间未知"}`}
          <ChevronRight size={14} aria-hidden="true" /></span>}
    </button>;
  })}</div>;
}

function RiskSummary({order,snapshot,currency}:{order:Order;snapshot:Snapshot;currency:string}) {
  const instrument=snapshot.instruments?.find(i=>i.symbol===order.symbol);
  const tick=instrument?.tick_size??order.valuation?.tick_size;
  const value=Number(instrument?.tick_value??order.valuation?.tick_value);
  const direction=side(order)==="buy"?1:-1;
  const start=Number(order.open_price), stop=Number(order.sl), initial=Number(order.position?.initial_sl);
  const unit=direction*(start-initial);
  const quote=snapshot.quotes?.[order.symbol];
  const latest=order.valuation&&(!quote||order.valuation.observed_at>quote.observed_at)?order.valuation:quote;
  const current=Number(direction===1?latest?.bid:latest?.ask);
  const progress=direction*(current-start)/unit;
  const basis=order.position?.risk_basis;
  const known=unit>0&&initial>0&&basis!=="unknown";
  const cost=(distance:number,lots?:string)=>{
    if(distance===0)return "0.00 "+currency;
    const estimate=distance*Number(lots)*value/Number(tick);
    return Number(tick)>0&&value>0&&Number.isFinite(estimate)?money(estimate.toFixed(10))+" "+currency:"待核对";
  };
  const exposure=direction*(start-stop);
  return <section className="ticket-risk">
    <div className="ticket-hero">
      <small>净浮盈亏 · {currency}</small>
      <div><strong><Profit value={netProfit(order)}/></strong>
        {known&&current>0&&Number.isFinite(progress)&&<b className={progress<0?"trade-loss":"trade-gain"}>
          {progress>0?"+":""}{progress.toFixed(2)}R</b>}</div>
      <PositionPrices order={order} quote={quote} tickSize={tick}/>
    </div>
    <strong>价格与风险</strong>
    <dl>
      <div><dt>止损 / 止盈</dt><dd>{protection(order.sl)} / {protection(order.tp)}</dd></div>
      {known&&<div><dt>{basis==="adoption"?"接管风险":basis==="specified"?"指定基准风险":"初始风险"}</dt>
        <dd>{cost(unit,order.position?.original_lots)}</dd></div>}
      <div><dt>当前价格风险</dt><dd>{stop>0?cost(Math.max(0,exposure),order.lots):"未设止损"}</dd></div>
      {known&&stop>0&&<div><dt>已降低风险</dt><dd>{cost(Math.max(0,unit*Number(order.position?.original_lots)-Math.max(0,exposure)*Number(order.lots)),"1")}</dd></div>}
      {stop>0&&exposure<0&&<div><dt>止损锁定盈利</dt><dd>{cost(-exposure,order.lots)}</dd></div>}
      {known&&<div><dt>基准 1R</dt><dd>{displayDecimal(unit.toFixed(10),decimalPlaces(tick))}</dd></div>}
    </dl>
    <small>按当前合约估算，不含手续费、隔夜费和滑点。</small>
  </section>;
}

export function TradingOrderFacts({ order, currency, lotStep,snapshot }: { order: Order; currency: string; lotStep?: string;snapshot?:Snapshot }) {
  const live=order.status==="position"&&snapshot;
  const closed = order.status === "closed";
  const pending = order.status === "pending" || order.status === "cancelled";
  return <div className="mobile-trading trading-order-detail">
    <strong className="order-detail-title">{order.symbol} · {orderType(order)} {displayDecimal(order.lots, decimalPlaces(lotStep ?? "0.01"))} 手</strong>
    {live&&<RiskSummary order={order} snapshot={live} currency={currency}/>}
    <details open={!live}><summary>券商信息 · <span>#{order.ticket}</span></summary>
    <dl className="mobile-facts">

      <div><dt>{pending ? "挂单价" : "开仓价"}</dt><dd>{price(order.open_price)}</dd></div>
      {closed && <div><dt>平仓价</dt><dd>{price(order.close_price ?? undefined)}</dd></div>}
      {!live&&<div><dt>止损 / 止盈</dt><dd>{protection(order.sl)} / {protection(order.tp)}</dd></div>}
      <div><dt>{timeLabel(order)}时间（券商）</dt><dd>{order.broker_time || "未知"}</dd></div>
      {(order.status !== "pending") && <>
        <div><dt>{order.status === "position" ? "浮动盈亏" : "交易盈亏"}（{currency}）</dt><dd><Profit value={order.profit} /></dd></div>
        <div><dt>佣金 / 隔夜费（{currency}）</dt><dd>{money(order.commission ?? undefined)} / {money(order.swap ?? undefined)}</dd></div>
      </>}
      {!pending && <div className="order-net"><dt>{closed ? "已实现净盈亏" : "净浮盈亏"}（{currency}）</dt><dd><Profit value={netProfit(order)} /></dd></div>}
    </dl></details>
  </div>;
}
