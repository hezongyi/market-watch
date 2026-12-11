import { useRef, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { displayTime } from "../displayTime";
import { Badge } from "../components/ui/badge";
import { price } from "./format";
import TradingDisclosure from "./TradingDisclosure";
import { actions, orderTypes, planPhases, phases, trading, type Plan, type Spec } from "./trading";

const triggers: Record<string, string> = { immediate: "立即执行", cross_above: "上穿", cross_below: "下穿", expiry: "到期", drawing_cross: "穿越画线" };

export function PlanSummary({ spec, showTitle = true }: { spec: Spec; showTitle?: boolean }) {
  return <section className="trading-summary">
    {showTitle && <h3>{spec.title}</h3>}
    <dl className="mobile-facts">{spec.entry_deadline && <div><dt>停止新入场</dt><dd>{displayTime(spec.entry_deadline)}</dd></div>}<div><dt>{spec.entry_deadline ? "持仓管理截止" : "有效至"}</dt><dd>{displayTime(spec.expires_at)}</dd></div>
      <div><dt>账户累计风险上限</dt><dd>{spec.max_account_risk_usd} USD</dd></div></dl>
    {spec.steps.filter(step => step.intent.action === "close").length > 1 && <p>退出同时触发时按下列顺序，以上一步券商确认后的余量为准。</p>}
    {spec.steps.map((step, index) => <section className="trading-step" key={step.id}>
      {step.intent.protection_policy === "explicit_clear_sl_demo_v1" && <p role="alert">此旧计划要求清除止损，已禁止执行。</p>}
      <h4><span>{index + 1}</span>{actions[step.intent.action]} · {step.intent.symbol}</h4>
      <dl className="mobile-facts">
        {step.intent.order_type && <div><dt>方向</dt><dd>{orderTypes.find(t => t.value === step.intent.order_type)?.label || step.intent.order_type}</dd></div>}
        <div><dt>数量</dt><dd>{step.intent.close_remaining ? "全部已核实余仓" : step.intent.original_fraction ? `原始仓位的 ${Number(step.intent.original_fraction) * 100}%（按最小步长向下取整）` : step.intent.lots ? `${step.intent.lots} 手` : "保持原数量"}</dd></div>
        {step.intent.original_fraction && <div><dt>分批手数不足</dt><dd>{step.intent.small_share_policy === "close_remaining" ? "本步骤平全部余仓" : "跳过本次入场"}</dd></div>}
        {step.condition?.drawing && <div><dt>画线退出</dt><dd>{step.condition.drawing.alert_id} · v{step.condition.drawing.version} · {step.condition.drawing.mode === "close" ? "收盘" : "盘中"}</dd></div>}
        {(step.intent.position_step || step.intent.ticket) && <div><dt>订单</dt><dd>{step.intent.position_step ? `跟踪入场步骤 ${step.intent.position_step}` : step.intent.ticket}</dd></div>}
        {step.intent.price != null && <div><dt>价格 / 市价参考</dt><dd>{step.intent.price}</dd></div>}
        <div><dt>止损 / 止盈</dt><dd>{step.intent.sl === "0" ? "清除" : step.intent.sl ?? "保持"} / {step.intent.tp === "0" ? "清除" : step.intent.tp ?? (step.intent.action === "open" ? "未设置" : "保持")}</dd></div>

        <div><dt>单步风险上限</dt><dd>{step.intent.max_loss_usd} USD</dd></div>
        <div><dt>触发</dt><dd>{triggers[step.condition?.kind || "immediate"] || step.condition?.kind} {step.condition?.threshold}{step.condition?.kind && step.condition.kind !== "immediate" && ` · ${step.condition.source || "MT4 Bid"}`}</dd></div>
        {step.after && <div><dt>前置步骤</dt><dd>{step.after}</dd></div>}
        {step.condition?.dynamic && <>
          <div><dt>自建来源 / 修订</dt><dd>{step.condition.dynamic.composite_id} / {step.condition.dynamic.revision_id}</dd></div>
          <div><dt>动态阈值</dt><dd>{step.condition.dynamic.boundary} {step.condition.dynamic.direction === "above" ? "+" : "−"} 0.3 × H4 ATR14 · {step.condition.dynamic.calendar}</dd></div>
          <div><dt>止损向外缓冲</dt><dd>{step.condition.dynamic.stop_buffer || "0"}</dd></div>
          <div><dt>根部冻结</dt><dd>{step.condition.dynamic.root_policy === "submit_observed_h4_demo_v1" ? "提交时已观察 H4 高低点" : "批准的固定止损"}</dd></div>
        </>}
        {step.intent.sizing === "risk_budget_usd_v1" && <div><dt>手数规则</dt><dd>按单步美元风险向下取整，手数为上限</dd></div>}
        {step.intent.sl_policy === "entry_break_even_v1" && <div><dt>止损规则</dt><dd>原始实际入场价保护（未扣费用）</dd></div>}
      </dl>
      <TradingDisclosure title="执行细节"><dl className="mobile-facts">
        <div><dt>步骤标识</dt><dd>{step.id}</dd></div>
        <div><dt>最大点差 / 偏离</dt><dd>{step.intent.max_spread} / {step.intent.max_deviation}</dd></div>
        <div><dt>合约版本</dt><dd>{step.intent.rule_version}</dd></div>
      </dl></TradingDisclosure>
    </section>)}
    <p className="more-description">{spec.notify_ntfy ? "按交易告警设置推送。" : "仅记录事件。"}成交价与实际损失以券商回报为准。</p>
  </section>;
}

export default function TradingPlanSheet({ accountLabel, accountId, plan, disabled, changed, busyChanged }: {
  accountLabel: string; accountId: string; plan: Plan; disabled: boolean; changed(): void; busyChanged?(busy: boolean): void;
}) {
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const keys = useRef<Record<string, string>>({});
  async function act(name: string, fn: (key: string) => Promise<unknown>) {
    if (busy || disabled) return;
    const key = keys.current[name] ||= crypto.randomUUID();
    setBusy(true); busyChanged?.(true); setError("");
    try { await fn(key); changed(); }
    catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); busyChanged?.(false); }
  }
  return <div className="mobile-trading">
    <div className="trading-context"><Badge variant="outline">{accountLabel} · {planPhases[plan.state] || plan.state} · v{plan.version}</Badge><h3>{plan.spec.title}</h3></div>
    {plan.broker_review && <section className="trading-review">
      <p><strong>下一步</strong> · {plan.broker_review.next_steps.join("、") || "无待执行步骤"}</p>
      {Object.entries(plan.broker_review.quantity_difference).map(([ticket, lots]) => <p role="alert" key={ticket}>#{ticket} 数量待核对，差额 {lots} 手</p>)}
      {Object.keys(plan.broker_review.protection_conflicts).map(ticket => <p role="alert" key={ticket}>#{ticket} 保护与确认值不一致</p>)}
      {!!plan.broker_review.unresolved_commands.length && <p role="alert">待核对指令 {plan.broker_review.unresolved_commands.length} 条</p>}
      {!plan.broker_review.complete && <p role="alert">券商快照不完整</p>}
      <TradingDisclosure title="券商对账" meta={`${plan.broker_review.orders.length} 笔关联活动订单`}>
        <p>{displayTime(plan.broker_review.observed_at ?? undefined)} · {plan.broker_review.complete ? "完整快照" : "快照不完整"}</p>
        {plan.broker_review.orders.map(o => <p key={o.ticket}>#{o.ticket} · {o.symbol} · {o.lots} 手 · {o.status === "pending" ? "挂单" : "持仓"} · SL {price(o.sl)} / TP {price(o.tp)}</p>)}
        {plan.broker_review.history_truncated && <p>券商仅返回部分历史</p>}
        {!!plan.broker_review.history.length && <details><summary>关联券商历史（{plan.broker_review.history.length}）</summary>
          {plan.broker_review.history.map((o, i) => <p key={i}>#{o.ticket} · {o.lots} 手 · {o.status === "cancelled" ? "已撤单" : `平仓价 ${price(o.close_price ?? undefined)}`} · {o.broker_time}</p>)}</details>}
      </TradingDisclosure>
    </section>}
    <PlanSummary spec={plan.spec} showTitle={false} />
    {plan.approved_spec && plan.approved_version !== plan.version && <details><summary>仍在管理的批准版本 {plan.approved_version}</summary><PlanSummary spec={plan.approved_spec} /></details>}
    <details><summary>版本内容摘要</summary><p className="trading-hash">{plan.digest}</p></details>
    <p className="more-description">批准仅适用于这份账户、版本和列出的动作。手机关闭后后台仍可运行；Windows 离线时动态管理暂停，券商已有 SL/TP 与挂单继续有效。</p>
    {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    {plan.state !== "archived" && <div className="trading-actions">
      {plan.approved_version !== plan.version && <Button disabled={disabled || busy} onClick={() => void act("approve", async key => {
        const preview = await trading.preview(accountId, plan.id);
        if (preview.issues.length) throw new Error(preview.steps?.find(s => s.error?.message)?.error?.message || preview.issues.join("、"));
        await trading.approve(accountId, plan, key);
      })}>批准当前版本</Button>}
      {plan.approved_version && <>
        {plan.state !== "active" && <Button disabled={disabled || busy} onClick={() => void act("activate", key => trading.control(accountId, plan, "activate", key))}>激活批准计划</Button>}
        <TradingDisclosure title="计划管理"><div className="trading-actions">
        <Button variant="outline" disabled={disabled || busy} onClick={() => void act("pause", key => trading.control(accountId, plan, "pause_entries", key))}>暂停新增入场</Button>
        <Button variant="outline" disabled={disabled || busy} onClick={() => void act("stop", key => trading.control(accountId, plan, "stop_management", key))}>停止动态管理</Button>
        <Button variant="outline" disabled={disabled || busy} onClick={() => void act("archive", key => trading.control(accountId, plan, "archive", key))}>核对后归档</Button></div></TradingDisclosure>
      </>}
    </div>}
    {plan.conditions?.map(c => <section className="trading-step" key={c.step_id}><strong>{c.step_id} · 条件观测</strong><p>{c.evidence.reason || `${c.evidence.source} · 阈值 ${c.evidence.threshold}`}</p><small>{displayTime(c.evidence.unavailable_at || c.evidence.observed_at)}</small></section>)}
    {plan.commands.map(cmd => <section className="trading-step" key={cmd.id}><strong>{cmd.step_id} · {phases[cmd.state] || cmd.state}</strong>
      {cmd.state === "unknown" && <div className="trading-review"><p role="alert">{actions[cmd.payload.action]}结果待核对。请先在 MT4 核对此品种及订单的当前状态和历史，再到「更多 → 日志 → 交易」查看回执。确认前请勿重复提交。</p></div>}
      <p className="trading-hash">{cmd.id}</p></section>)}
  </div>;
}
