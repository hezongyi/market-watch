// Adapt a synthetic preview snapshot to existing read-only mobile component props.
import { createMemoryRouter, RouterProvider } from "react-router-dom";
export { AccountIdentity } from "../../../web/src/mobile/trading/AccountIdentity";
export { EntryGroup, EntryRow } from "../../../web/src/mobile/trading/EntryRows";
import PlanReplay from "../../../web/src/mobile/trading/PlanReplay";
import PlanFullPage from "../../../web/src/mobile/trading/PlanFullPage";
import PlanVersions from "../../../web/src/mobile/trading/PlanVersions";
import PlanWatchTimeline, { PlanEventDetail } from "../../../web/src/mobile/trading/PlanWatchTimeline";
import PlanHoldings from "../../../web/src/mobile/trading/PlanHoldings";
import { modules, PlanDetailLinks } from "../../../web/src/mobile/trading/PlanOverview";
import { OrderParts } from "../../../web/src/mobile/trading/OrderParts";
import { PreviewPlot } from "../../../web/src/mobile/trading/EntryChart";
import { CandleProvider } from "../../../web/src/mobile/candlePalette";
import { summarizePnl, pnlDecimal } from "../../../web/src/mobile/trading/orderPnl";
import { money } from "../../../web/src/mobile/trading/format";
import { useRef } from "react";
export { modules, PlanDetailLinks, OrderParts, PreviewPlot, CandleProvider };
export function mount(App) {
  const router = createMemoryRouter([{ path: "/", element: <App /> }]);
  return <RouterProvider router={router} />;
}
export function Page({ title, subtitle, back, manage, children, screen, positions }) {
  const allow = useRef(true);
  return (
    <PlanFullPage
      title={title}
      subtitle={<div className="trading-plan-subtitle">{subtitle}</div>}
      entryKey={screen}
      positions={positions}
      busy={false}
      dirty={false}
      allowNavigation={allow}
      back={back}
      manage={manage}
    >
      {() => children}
    </PlanFullPage>
  );
}
export function orders(p) {
  const live = p.tickets.filter((t) => t.state === "open");
  if (!live.length) return [];
  const tick = p.buy ? 1 : -1,
    first = live[0];
  const movement = live.every((t) => t.safe)
    ? 0.0036
    : live.some((t) => t.safe)
      ? 0.0002
      : ((Math.round(first.entry * 1e5) % 9) - 4) * 0.00016;
  const quote = (first.entry + tick * movement).toFixed(5);
  return live.map((t) => {
    const change = (Number(quote) - t.entry) * tick;
    const profit = (change * 1e5 * Number(t.lot)) / (p.symbol === "USDCAD" ? 1.4462 : 1);
    return {
      ticket: String(70400 + t.no),
      index: t.no,
      symbol: p.symbol,
      order_type: p.buy ? "buy" : "sell",
      status: "position",
      open_price: t.entry.toFixed(5),
      lots: t.lot,
      quote,
      sl: t.sl,
      tp: t.tp ?? "0",
      profit: profit.toFixed(2),
      commission: (-4 * t.lot).toFixed(2),
      swap: "0",
    };
  });
}
export function net(p) {
  const amount = Number(pnlDecimal(summarizePnl(orders(p)).total));
  return (
    <span className={amount < 0 ? "red" : "green"}>
      {amount > 0 ? "+" : ""}
      {money(amount.toFixed(2))}
    </span>
  );
}
export function approval(p, manage = false) {
  const open = p.tickets?.filter((t) => t.state === "open") ?? [];

  const lots = manage ? open.reduce((n, t) => n + Number(t.lot), 0).toFixed(2) : p.lots;
  return [
    p.frame,
    (manage ? "持仓 " : "") + lots + " 手",
    (manage ? "持仓止损 " : "初始止损 ") + (p.locked ? "保留各票保本" : p.sl),
    "保本 " + (p.protect ? p.be : "未设"),
    "止盈 " + (p.profit ? p.tp : "未设"),
  ].join(" · ");
}
export function snapshot(p) {
  const live = orders(p);
  const steps = [
    {
      id: "entry",
      module: "entry",
      intent: { action: "open", order_type: p.buy ? "buy_stop" : "sell_stop", symbol: p.symbol, sl: p.sl },
    },
  ];
  if (p.protect)
    steps.push({
      id: "be",
      module: "protection",
      intent: { action: "modify", sl_policy: "entry_break_even_v1" },
    });
  const spec = {
    title: p.name?.trim() || p.symbol + " · 趋势线" + (p.buy ? "做多" : "做空"),
    management_end: "until_flat",
    steps,
    idea: p.legacy
      ? "存量分票持仓，按原授权逐票管理。"
      : p.frame +
        " 趋势线突破后入场，先核对每票止损。" +
        (p.protect ? "到价后逐票移动保本。" : "固定止损，不自动移动。"),
  };
  let version = 1;
  return {
    spec,
    approved_spec: spec,
    id: "demo",
    state: ["closed", "cancelled"].includes(p.stage) ? "completed" : "active",
    version: p.revision,
    approved_version: p.revision,
    commands: [],
    timeline: p.events.map(({ minute, msg, approval }, i) => {
      const approved = !!approval;
      if (i && approved) version++;
      const warning = /缺少止损|中断|被拒|未收到|缺少|不足|不完整|不可用|未发现成交/.test(msg);
      return {
        id: String(i),
        observed_at: Date.UTC(2026, 11, 31, -8, minute),
        kind: approved ? (i ? "plan_applied" : "plan_approved") : warning ? "workflow_issue" : msg,
        payload: warning ? { reason: msg } : { version },
        msg,
        approval,
      };
    }),
    managed_positions: live.map((o) => ({
      ticket: o.ticket,
      source_plan_id: "demo",
      manager_plan_id: "demo",
      manager_version: p.tickets.find((t) => t.no === o.index).revision,
      initial_sl: p.tickets.find((t) => t.no === o.index).initialSL,
    })),
    rules: live.map((o) => ({ ticket: o.ticket, price_places: 5, quote: o.quote, state: "completed" })),
  };
}
export function HistoryPage({ p, view, id, open }) {
  const plan = snapshot(p);
  if (view === "event")
    return (
      <>
        <PlanEventDetail plan={plan} params={new URLSearchParams({ id })} />
        {plan.timeline[id]?.approval && (
          <section>
            <h3>当时批准的规则</h3>
            <p>{plan.timeline[id].approval}</p>
            <p>{plan.timeline[id].msg}</p>
          </section>
        )}
      </>
    );
  if (view === "versions")
    return (
      <PlanVersions
        plan={plan}
        eventDetail={open}
        summary={() => (
          <p>
            {p.legacy
              ? "初始入场后已逐票调整，详见订单。"
              : plan.timeline.findLast((event) => event.approval)?.approval}
          </p>
        )}
      />
    );
  return (
    <div className="plan-process">
      <PlanWatchTimeline plan={plan} openEvent={open} />
    </div>
  );
}
export function Holdings({ p, show }) {
  return (
    <PlanHoldings
      orders={orders(p)}
      plan={snapshot(p)}
      currency="USD"
      disabled
      openOrder={(o) => show(o.index)}
    />
  );
}

// Only the fixed closed example has a complete fee and exit fixture.
export function Replay({ p, show }) {
  const closed = p.tickets.filter((t) => t.state === "closed");
  const rows = closed.map((t) => ({
    id: String(t.no),
    ticket: String(70400 + t.no),
    index: t.no,
    symbol: p.symbol,
    lots: t.lot,
    ended: t.receipt?.ended,
    close_price: t.receipt?.price,
    net_complete: !!t.receipt,
    net: t.receipt?.net,
  }));
  const complete = rows.length > 0 && rows.every((o) => o.net_complete);
  return (
    <PlanReplay
      currency="USD"
      select={(o) => show(o.index)}
      plan={{
        plan_id: "demo",
        orders: rows,
        order_count: rows.length,
        traded: !!rows.length,
        net_complete: complete,
        net: complete
          ? (rows.reduce((c, o) => c + Math.round(Number(o.net) * 100), 0) / 100).toFixed(2)
          : undefined,
      }}
    />
  );
}
