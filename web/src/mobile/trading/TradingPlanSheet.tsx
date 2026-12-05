import { useRef, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Badge } from "../components/ui/badge";
import { actions, orderTypes, phases, trading, type Plan, type Spec } from "./trading";

export function PlanSummary({ spec }: { spec: Spec }) {
  return <section className="trading-summary">
    <h3>{spec.title}</h3>
    <dl className="mobile-facts"><div><dt>有效至</dt><dd>{new Date(spec.expires_at).toLocaleString()}</dd></div>
      <div><dt>账户累计风险上限</dt><dd>{spec.max_account_risk_usd} USD</dd></div></dl>
    {spec.steps.map(step => <section className="trading-step" key={step.id}>
      <h4>{step.id} · {actions[step.intent.action]}</h4>
      <dl className="mobile-facts">
        <div><dt>品种 / 方向</dt><dd>{step.intent.symbol} · {orderTypes.find(t => t.value === step.intent.order_type)?.label || "指定订单"}</dd></div>
        <div><dt>数量</dt><dd>{step.intent.lots ?? "保持"} 手</dd></div>
        <div><dt>订单</dt><dd>{step.intent.ticket || "新订单"}</dd></div>
        <div><dt>价格 / 市价参考</dt><dd>{step.intent.price ?? "保持"}</dd></div>
        <div><dt>止损 / 止盈</dt><dd>{step.intent.sl ?? "保持"} / {step.intent.tp ?? "保持"}</dd></div>
        <div><dt>最大点差 / 偏离</dt><dd>{step.intent.max_spread} / {step.intent.max_deviation}</dd></div>
        <div><dt>单步风险上限</dt><dd>{step.intent.max_loss_usd} USD</dd></div>
        <div><dt>触发</dt><dd>{step.condition?.kind || "immediate"} {step.condition?.threshold || ""} · {step.condition?.source || "MT4 Bid"}</dd></div>
        <div><dt>前置步骤</dt><dd>{step.after || "无"}</dd></div>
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
    <Badge variant="outline">版本 {plan.version} · {plan.state}</Badge>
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
      </>}
    </div>
    {plan.commands.map(cmd => <section className="trading-step" key={cmd.id}><strong>{cmd.step_id} · {phases[cmd.state] || cmd.state}</strong><p className="trading-hash">{cmd.id}</p></section>)}
  </div>;
}
