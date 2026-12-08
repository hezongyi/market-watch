import { ChevronRight, ClipboardList, Layers } from "lucide-react";
import { Button } from "../components/ui/button";
import { money } from "./format";
import type { Account } from "./trading";

export default function TradingOverview({
  account,
  onNavigate,
}: {
  account: Account;
  onNavigate(tab: "plans" | "orders"): void;
}) {
  const {
    identity: { currency },
    snapshot,
  } = account;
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
    </>
  );
}
