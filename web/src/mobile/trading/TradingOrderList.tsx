import { ChevronRight } from "lucide-react";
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

function PositionSummary({ positions, complete, outdated }: {
  positions: Order[]; complete: boolean; outdated: boolean;
}) {
  const { total, gain, loss, missing } = summarizePnl(positions);
  const known = positions.length > missing;
  const gross = gain - loss;
  const split = known && gross > 0n && !missing && complete;
  return <section className="position-summary" aria-label="持仓盈亏汇总">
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
  </section>;
}

export function TradingOrderList({ orders, snapshot, plans, complete, partial, outdated, onSelect }:
  OrderListProps & { complete: boolean; partial: boolean; outdated: boolean }) {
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
    {!!positions.length && <PositionSummary positions={positions} complete={complete} outdated={outdated} />}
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
          {plansForTicket(plans, order.ticket).map(plan => <small className="order-plan-link" key={plan.id}>计划 · {plan.spec.title}</small>)}</span>
        <b>{pending ? price(order.open_price) : order.status === "cancelled" ? "已撤单" :
          <Profit value={netProfit(order)} />}</b>
      </span>
      {position ? <PositionPrices order={order} quote={snapshot.quotes?.[order.symbol]} tickSize={rule?.tick_size} /> :
        <span className="order-secondary">{pending ? orderType(order) : `${timeLabel(order)} ${order.broker_time || "时间未知"}`}
          <ChevronRight size={14} aria-hidden="true" /></span>}
    </button>;
  })}</div>;
}

export function TradingOrderFacts({ order, currency, lotStep }: { order: Order; currency: string; lotStep?: string }) {
  const closed = order.status === "closed";
  const pending = order.status === "pending" || order.status === "cancelled";
  return <div className="mobile-trading trading-order-detail">
    <strong className="order-detail-title">{order.symbol} · {orderType(order)} {displayDecimal(order.lots, decimalPlaces(lotStep ?? "0.01"))} 手</strong>
    <dl className="mobile-facts">
      <div><dt>订单号</dt><dd>#{order.ticket}</dd></div>
      <div><dt>{pending ? "挂单价" : "开仓价"}</dt><dd>{price(order.open_price)}</dd></div>
      {closed && <div><dt>平仓价</dt><dd>{price(order.close_price ?? undefined)}</dd></div>}
      <div><dt>止损 / 止盈</dt><dd>{protection(order.sl)} / {protection(order.tp)}</dd></div>
      <div><dt>{timeLabel(order)}时间（券商）</dt><dd>{order.broker_time || "未知"}</dd></div>
      {(order.status !== "pending") && <>
        <div><dt>{order.status === "position" ? "浮动盈亏" : "交易盈亏"}（{currency}）</dt><dd><Profit value={order.profit} /></dd></div>
        <div><dt>佣金 / 隔夜费（{currency}）</dt><dd>{money(order.commission ?? undefined)} / {money(order.swap ?? undefined)}</dd></div>
      </>}
      {!pending && <div className="order-net"><dt>{closed ? "已实现净盈亏" : "净浮盈亏"}（{currency}）</dt><dd><Profit value={netProfit(order)} /></dd></div>}
    </dl>
  </div>;
}
