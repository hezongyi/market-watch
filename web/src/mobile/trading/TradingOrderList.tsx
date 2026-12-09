import { useState } from "react";
import { ChevronRight } from "lucide-react";
import { decimalUnits, fixedUnits } from "../positionCalculator";
import { money, price } from "./format";
import { orderTypes, type Order } from "./trading";
type Quote = { bid: string; ask: string };

const side = (order: Order) => order.order_type.startsWith("buy") ? "buy" : "sell";
const orderType = (order: Order) => orderTypes.find(t => t.value === order.order_type)?.label || order.order_type;
const protection = (value: string) => Number(value) === 0 ? "未设" : price(value);
const timeLabel = (order: Order) => ({ position: "开仓", pending: "挂单", closed: "平仓", cancelled: "撤单" })[order.status];

function netProfit(order: Order) {
  let total = 0n;
  for (const value of [order.profit, order.commission, order.swap]) {
    if (value == null) return;
    const negative = value.startsWith("-");
    const units = decimalUnits(negative ? value.slice(1) : value, 10);
    if (units == null) return;
    total += negative ? -units : units;
  }
  return (total < 0n ? "-" : "") + fixedUnits(total < 0n ? -total : total, 10);
}

function Profit({ value }: { value?: string | null }) {
  if (value == null) return <>未知</>;
  const amount = money(value);
  const sign = amount === "0.00" ? 0 : Math.sign(Number(value));
  return <span className={sign > 0 ? "trade-gain" : sign < 0 ? "trade-loss" : undefined}>{sign > 0 && "+"}{amount}</span>;
}

function TradingOrderRow({ order, quote, onSelect }: { order: Order; quote?: Quote; onSelect(order: Order): void }) {
  const [openLevel, setOpenLevel] = useState<"sl" | "tp">();
  const historical = order.status === "closed" || order.status === "cancelled";
  const buy = order.order_type.startsWith("buy");
  const current = quote ? (order.status === "position" ? (buy ? quote.bid : quote.ask) : (buy ? quote.ask : quote.bid)) : undefined;
  const detailId = `order-${order.ticket}-${openLevel || "level"}`;
  const level = openLevel === "sl" ? order.sl : order.tp;
  const levelName = openLevel === "sl" ? "止损" : "止盈";
  const position = order.status === "position";
  return <article className="trading-order-row" data-position={position || undefined}>
    <div className="trading-order-summary">
      <button className="order-line trading-order-main" type="button" aria-haspopup="dialog" onClick={() => onSelect(order)}>
        <span className="order-identity"><strong>{order.symbol}</strong>
          <small>{side(order)} {order.lots}</small></span>
        <b>{order.status === "cancelled" ? "已撤单" : order.status === "pending" ? price(order.open_price) :
          <Profit value={historical ? netProfit(order) : order.profit} />}</b>
        {!position && <ChevronRight size={14} aria-hidden="true" />}
      </button>
      {historical
        ? <div className="order-line order-secondary"><span>{timeLabel(order)} {order.broker_time || "时间未知"}</span></div>
        : <div className="order-levels">
            <button type="button" aria-label={`查看止损价，当前为 ${protection(order.sl)}`} aria-expanded={openLevel === "sl"}
              aria-controls={detailId} className={`order-level-trigger ${Number(order.sl) > 0 ? "" : "trade-loss"}`}
              onClick={() => setOpenLevel(value => value === "sl" ? undefined : "sl")}>止损 {protection(order.sl)}</button>
            <span aria-hidden="true">·</span>
            <button type="button" aria-label={`查看止盈价，当前为 ${protection(order.tp)}`} aria-expanded={openLevel === "tp"}
              aria-controls={detailId} className="order-level-trigger"
              onClick={() => setOpenLevel(value => value === "tp" ? undefined : "tp")}>止盈 {protection(order.tp)}</button>
            {position && <ChevronRight size={14} aria-hidden="true" />}
          </div>}
    </div>
    {openLevel && <div className="order-level-detail" id={detailId} aria-live="polite">
      <span>{levelName}价 <strong>{protection(level)}</strong></span>
      <span aria-hidden="true">→</span>
      <span>当前价 <strong>{current == null ? "暂无报价" : price(current)}</strong></span>
    </div>}
  </article>;
}

export function TradingOrderList({ orders, quotes, onSelect }: {
  orders: Order[]; quotes?: Record<string, Quote>; onSelect(order: Order): void;
}) {
  return <div className="trading-order-list">{orders.map(order =>
    <TradingOrderRow key={JSON.stringify([order.ticket, order.status, order.lots, order.broker_time])}
      order={order} quote={quotes?.[order.symbol]} onSelect={onSelect} />)}
  </div>;
}

export function TradingOrderFacts({ order, currency }: { order: Order; currency: string }) {
  const closed = order.status === "closed";
  const pending = order.status === "pending" || order.status === "cancelled";
  return <div className="mobile-trading trading-order-detail">
    <strong>{order.symbol} · {orderType(order)} {order.lots} 手</strong>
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
      {closed && <div><dt>已实现净盈亏（{currency}）</dt><dd><Profit value={netProfit(order)} /></dd></div>}
    </dl>
  </div>;
}
