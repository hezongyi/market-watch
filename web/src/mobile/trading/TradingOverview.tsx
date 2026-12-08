import { ChevronRight, ClipboardList, Layers } from "lucide-react";
import { Button } from "../components/ui/button";
import TradingDisclosure from "./TradingDisclosure";
import { displayTime, displayClock } from "../displayTime";
import { money, price } from "./format";
import type { Account } from "./trading";

export default function TradingOverview({
  account,
  readAt,
  onNavigate,
}: {
  account: Account;
  readAt?: number;
  onNavigate(tab: "plans" | "orders"): void;
}) {
  const {
    identity: { currency },
    snapshot,
  } = account;
  const quotes = Object.entries(snapshot.quotes || {});
  const orderCount = account.page?.orders_total ?? snapshot.orders.length;
  const planCount = account.page?.plans_total ?? account.plans.length;
  const positions = snapshot.orders.filter(order => order.status === "position").length;
  const pending = snapshot.orders.filter(order => order.status === "pending").length;
  const drafts = account.plans.filter(plan => plan.state === "draft").length;
  const active = account.plans.filter(plan => plan.state === "active").length;
  const planSummary = [
    drafts > 0 && `${drafts} 份草稿`,
    active > 0 && `${active} 份管理中`,
  ].filter(Boolean).join(" · ");
  const orderSummary = [
    positions > 0 && `${positions} 笔持仓`,
    pending > 0 && `${pending} 笔挂单`,
  ].filter(Boolean).join(" · ");
  const connections = [
    ["EA", snapshot.ea_online, "在线", "离线"],
    ["券商", snapshot.broker_online, "在线", "离线"],
    ["EA 交易许可", snapshot.trading_allowed, "已开启", "已关闭"],
  ] as const;

  return (
    <>
      <section className="trading-assets" aria-label="账户资金">
        <dl>
          <div className="trading-equity">
            <dt>
              账户权益 <span>{currency}</span>
            </dt>
            <dd>{money(snapshot.equity)}</dd>
          </div>
          <div>
            <dt>余额 {currency}</dt>
            <dd>{money(snapshot.balance)}</dd>
          </div>
          <div>
            <dt>可用保证金 {currency}</dt>
            <dd>{money(snapshot.free_margin)}</dd>
          </div>
        </dl>
      </section>
      <h2>交易动态</h2>
      <div className="trading-activity">
        <Button variant="ghost" onClick={() => onNavigate("plans")}>
          <ClipboardList aria-hidden="true" /><span>交易计划</span>
          <small>{account.page?.next_plan_offset == null && planSummary || `共 ${planCount} 份`}</small>
          <ChevronRight aria-hidden="true" />
        </Button>
        <Button variant="ghost" onClick={() => onNavigate("orders")}>
          <Layers aria-hidden="true" /><span>持仓与挂单</span>
          <small>{account.page?.next_order_offset != null ? `共 ${orderCount} 笔` : orderSummary || (snapshot.complete ? "快照为空仓" : "等待完整快照")}</small>
          <ChevronRight aria-hidden="true" />
        </Button>
      </div>
      <TradingDisclosure title="连接与报价" meta={readAt ? `读取于 ${displayClock(readAt)}` : undefined}>
      <h3>终端状态</h3>
      <p className="trading-caption">{account.identity.server}</p>
      <dl className="trading-connections">
        {connections.map(([label, value, enabled, disabled]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd data-on={value === true}>
              {value == null ? "未知" : value ? enabled : disabled}
            </dd>
          </div>
        ))}
      </dl>
      <h3>券商报价</h3>
      {quotes.length > 0 ? (
        <table className="trading-quotes">
          <thead>
            <tr>
              <th scope="col">品种</th>
              <th scope="col">买价 Bid</th>
              <th scope="col">卖价 Ask</th>
            </tr>
          </thead>
          <tbody>
            {quotes.map(([symbol, q]) => (
              <tr key={symbol}>
                <th scope="row">
                  {symbol}
                  <small>
                    {q.observed_at
                      ? displayTime(q.observed_at, true)
                      : "等待新报价"}
                  </small>
                </th>
                <td>{price(q.bid)}</td>
                <td>{price(q.ask)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <p className="trading-empty">暂无券商报价</p>
      )}
      <p className="trading-caption">
        账户金额以 {currency} 计；计划风险上限以 USD 计。
        {currency === "CHF" &&
          "风险按券商 USDCHF Bid 换算，汇率过期时停止新增风险。"}
      </p>
      {currency === "CHF" && (
        <p className="trading-caption">
          USDCHF 换算报价：
          {snapshot.usd_chf_quote
            ? `Bid ${price(snapshot.usd_chf_quote.bid)} / Ask ${price(snapshot.usd_chf_quote.ask)} · ${snapshot.usd_chf_quote.observed_at ? displayTime(snapshot.usd_chf_quote.observed_at) : "等待新报价"}`
            : "尚未同步"}
        </p>
      )}
      <p className="trading-caption">
        Windows 或 EA 离线时，动态管理暂停。已有挂单和止损止盈仍由券商处理。
      </p>
      </TradingDisclosure>
    </>
  );
}
