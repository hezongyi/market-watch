import { useRef, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { displayTime } from "../displayTime";
import { Badge } from "../components/ui/badge";
import { actions, orderTypes, planPhases, phases, trading, type Plan, type Spec } from "./trading";

export function PlanSummary({ spec }: { spec: Spec }) {
  return <section className="trading-summary">
    <h3>{spec.title}</h3>
    <dl className="mobile-facts"><div><dt>手机推送</dt><dd>{spec.notify_ntfy ? "按交易告警通知与静音设置发送" : "仅保留事件记录"}</dd></div>{spec.entry_deadline && <div><dt>停止新入场</dt><dd>{displayTime(spec.entry_deadline)}</dd></div>}<div><dt>{spec.entry_deadline ? "持仓管理截止" : "有效至"}</dt><dd>{displayTime(spec.expires_at)}</dd></div>
      <div><dt>账户累计风险上限</dt><dd>{spec.max_account_risk_usd} USD</dd></div></dl>
    {spec.steps.filter(step => step.intent.action === "close").length > 1 && <p>退出同时触发时按下列顺序，以上一步券商确认后的余量为准。</p>}
    {spec.steps.map(step => <section className="trading-step" key={step.id}>
      {step.intent.protection_policy === "explicit_clear_sl_demo_v1" && <p role="alert">明确清除止损：该 Demo 仓位将失去止损保护，账户累计风险不可计算；新的入场会被阻断。</p>}
      <h4>{step.id} · {actions[step.intent.action]}</h4>
      <dl className="mobile-facts">
        <div><dt>品种 / 方向</dt><dd>{step.intent.symbol} · {orderTypes.find(t => t.value === step.intent.order_type)?.label || "指定订单"}</dd></div>
        <div><dt>数量</dt><dd>{step.intent.close_remaining ? "全部已核实余仓" : step.intent.original_fraction ? `原始仓位的 ${Number(step.intent.original_fraction) * 100}%（按最小步长向下取整）` : `${step.intent.lots ?? "保持"} 手`}</dd></div>
        {step.intent.original_fraction && <div><dt>分批手数不足</dt><dd>{step.intent.small_share_policy === "close_remaining" ? "本步骤平全部余仓" : "跳过本次入场"}</dd></div>}
        {step.condition?.drawing && <div><dt>画线退出</dt><dd>{step.condition.drawing.alert_id} · v{step.condition.drawing.version} · {step.condition.drawing.mode === "close" ? "收盘" : "盘中"}</dd></div>}
        <div><dt>订单</dt><dd>{step.intent.position_step ? `跟踪入场步骤 ${step.intent.position_step}` : step.intent.ticket || "新订单"}</dd></div>
        <div><dt>价格 / 市价参考</dt><dd>{step.intent.price ?? "保持"}</dd></div>
        <div><dt>止损 / 止盈</dt><dd>{step.intent.sl ?? "保持"} / {step.intent.tp ?? "保持"}</dd></div>
        <div><dt>最大点差 / 偏离</dt><dd>{step.intent.max_spread} / {step.intent.max_deviation}</dd></div>
        <div><dt>单步风险上限</dt><dd>{step.intent.max_loss_usd} USD</dd></div>
        <div><dt>触发</dt><dd>{step.condition?.kind || "immediate"} {step.condition?.threshold || ""} · {step.condition?.source || "MT4 Bid"}</dd></div>
        <div><dt>前置步骤</dt><dd>{step.after || "无"}</dd></div>
        {step.condition?.dynamic && <>
          <div><dt>自建来源 / 修订</dt><dd>{step.condition.dynamic.composite_id} / {step.condition.dynamic.revision_id}</dd></div>
          <div><dt>动态阈值</dt><dd>{step.condition.dynamic.boundary} {step.condition.dynamic.direction === "above" ? "+" : "−"} 0.3 × H4 ATR14 · {step.condition.dynamic.calendar}</dd></div>
          <div><dt>止损向外缓冲</dt><dd>{step.condition.dynamic.stop_buffer || "0"}</dd></div>
          <div><dt>根部冻结</dt><dd>{step.condition.dynamic.root_policy === "submit_observed_h4_demo_v1" ? "提交时已观察 H4 高低点" : "批准的固定止损"}</dd></div>
        </>}
        <div><dt>手数规则</dt><dd>{step.intent.sizing === "risk_budget_usd_v1" ? "按单步美元风险向下取整，手数为上限" : "固定手数 / 原始份额"}</dd></div>
        <div><dt>止损规则</dt><dd>{step.intent.sl_policy === "entry_break_even_v1" ? "原始实际入场价保护（未扣费用）" : "指定价格 / 保留"}</dd></div>
        <div><dt>合约版本</dt><dd>{step.intent.rule_version}</dd></div>
      </dl>
    </section>)}
    <p className="more-description">0 表示清除保护；“保持”表示保留原值。后台预检不能保证成交价或最大实际损失。</p>
  </section>;
}

export default function TradingPlanSheet({ accountId, plan, disabled, changed, busyChanged }: {
  accountId: string; plan: Plan; disabled: boolean; changed(): void; busyChanged?(busy: boolean): void;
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
    <Badge variant="outline">版本 {plan.version} · {planPhases[plan.state] || plan.state}</Badge>
    {plan.broker_review && <section className="trading-summary">
      <h3>券商对账</h3>
      <p>{displayTime(plan.broker_review.observed_at ?? undefined)} · {plan.broker_review.complete ? "完整快照" : "快照不完整"}</p>
      {plan.broker_review.orders.length === 0 && <p>当前快照中没有关联活动订单</p>}
      {plan.broker_review.orders.map(o => <p key={o.ticket}>#{o.ticket} · {o.symbol} · {o.lots} 手 · {o.status === "pending" ? "挂单" : "持仓"} · SL {o.sl} / TP {o.tp}</p>)}
      {Object.entries(plan.broker_review.quantity_difference).map(([ticket, lots]) => <p role="alert" key={ticket}>#{ticket} 数量待核对，差额 {lots} 手</p>)}
      {Object.keys(plan.broker_review.protection_conflicts).map(ticket => <p role="alert" key={ticket}>#{ticket} 保护与确认值不一致</p>)}
      {!!plan.broker_review.unresolved_commands.length && <p>待核对指令 {plan.broker_review.unresolved_commands.length} 条</p>}
      <p>下一步 · {plan.broker_review.next_steps.join("、") || "无待执行步骤"}</p>
      {plan.broker_review.history_truncated && <p>券商仅返回部分历史</p>}
      {!!plan.broker_review.history.length && <details><summary>关联券商历史（{plan.broker_review.history.length}）</summary>
        {plan.broker_review.history.map((o, i) => <p key={i}>#{o.ticket} · {o.lots} 手 · {o.status === "cancelled" ? "已撤单" : `平仓价 ${o.close_price ?? "未提供"}`} · {o.broker_time}</p>)}</details>}
    </section>}
    <PlanSummary spec={plan.spec} />
    {plan.approved_spec && plan.approved_version !== plan.version && <details><summary>仍在管理的批准版本 {plan.approved_version}</summary><PlanSummary spec={plan.approved_spec} /></details>}
    <details><summary>版本内容摘要</summary><p className="trading-hash">{plan.digest}</p></details>
    <p className="more-description">批准仅适用于这份账户、版本和列出的动作。手机关闭后后台仍可运行；Windows 离线时动态管理暂停，券商已有 SL/TP 与挂单继续有效。</p>
    {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    <div className="trading-actions">
      {plan.approved_version !== plan.version && <Button disabled={disabled || busy} onClick={() => void act("approve", async key => {
        const preview = await trading.preview(accountId, plan.id);
        if (preview.issues.length) throw new Error(preview.issues.join("、"));
        await trading.approve(accountId, plan, key);
      })}>批准当前版本</Button>}
      {plan.approved_version && <>
        <Button disabled={disabled || busy} onClick={() => void act("activate", key => trading.control(accountId, plan, "activate", key))}>激活批准计划</Button>
        <Button variant="outline" disabled={disabled || busy} onClick={() => void act("pause", key => trading.control(accountId, plan, "pause_entries", key))}>暂停新增入场</Button>
        <Button variant="outline" disabled={disabled || busy} onClick={() => void act("stop", key => trading.control(accountId, plan, "stop_management", key))}>停止动态管理</Button>
        <Button variant="outline" disabled={disabled || busy} onClick={() => void act("archive", key => trading.control(accountId, plan, "archive", key))}>核对后归档</Button>
      </>}
    </div>
    {plan.conditions?.map(c => <section className="trading-step" key={c.step_id}><strong>{c.step_id} · 条件观测</strong><p>{c.evidence.reason || `${c.evidence.source} · 阈值 ${c.evidence.threshold}`}</p><small>{displayTime(c.evidence.unavailable_at || c.evidence.observed_at)}</small></section>)}
    {plan.commands.map(cmd => <section className="trading-step" key={cmd.id}><strong>{cmd.step_id} · {phases[cmd.state] || cmd.state}</strong><p className="trading-hash">{cmd.id}</p></section>)}
  </div>;
}
