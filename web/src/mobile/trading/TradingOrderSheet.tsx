import { useRef, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Field, FieldGroup, FieldLabel } from "../components/ui/field";
import MobileSelect from "../MobileSelect";
import { PlanSummary } from "./TradingPlanSheet";
import { actions, orderTypes, phases, trading, type Account, type Intent, type Order, type Plan } from "./trading";

export default function TradingOrderSheet({ account, order, action = "open", online, changed, stateChanged }: {
  account: Account; order?: Order; action?: Intent["action"]; online: boolean; changed(): void;
  stateChanged(dirty: boolean, busy: boolean): void;
}) {
  const [symbol, setSymbol] = useState(order?.symbol || account.snapshot.instruments?.[0]?.symbol || "EURUSD");
  const [type, setType] = useState("buy"), [lots, setLots] = useState(order?.lots || "");
  const [price, setPrice] = useState(""), [sl, setSl] = useState(""), [tp, setTp] = useState("");
  const [spread, setSpread] = useState(""), [deviation, setDeviation] = useState("");
  const [loss, setLoss] = useState(""), [risk, setRisk] = useState("");
  const [minutes, setMinutes] = useState("30");
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [plan, setPlan] = useState<Plan>(), [result, setResult] = useState("");
  const request = useRef<unknown>(undefined), keys = useRef({ save: crypto.randomUUID(), approve: crypto.randomUUID(), submit: crypto.randomUUID() });
  const [, redraw] = useState(0);
  const dirty = useRef(false);
  const approvalDone = useRef(false);
  function edit(setter: (v: string) => void, value: string) { setter(value); dirty.current = true; stateChanged(true, false); }
  async function perform(fn: () => Promise<void>) {
    if (busy || !online) return;
    setBusy(true); stateChanged(dirty.current, true); setError("");
    try { await fn(); } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); stateChanged(dirty.current, false); }
  }
  const fields: [string, string, (s: string) => void][] = [
    ...(action === "open" || action === "close" ? [["手数", lots, setLots] as [string, string, (s: string) => void]] : []),
    ...(action === "open" || action === "modify" ? [
      ["价格 / 市价参考", price, setPrice], ["止损", sl, setSl], ["止盈", tp, setTp],
    ] as [string, string, (s: string) => void][] : []),
    ["最大点差（价格单位）", spread, setSpread], ["最大成交偏离（价格单位）", deviation, setDeviation],
    ["单步风险上限 USD", loss, setLoss], ["账户累计风险上限 USD", risk, setRisk], ["有效分钟", minutes, setMinutes],
  ];
  return <div className="mobile-trading">
    <p>{actions[action]} · 模拟账户 {account.identity.login}</p>
    {account.identity.currency === "CHF" && <p className="more-description">账户币种 CHF；下方风险上限仍以 USD 填写，按券商 USDCHF Bid 换算。汇率过期时禁止新增风险。</p>}
    {order && <p>订单 {order.ticket} · {order.symbol} · {order.lots} 手</p>}
    {!plan ? <FieldGroup>
      {action === "open" && <><Field><FieldLabel>品种</FieldLabel><MobileSelect label="交易品种" value={symbol} onChange={v => edit(setSymbol, v)} items={(account.snapshot.instruments || []).filter(i => ["EURUSD", "XAUUSD", "USDCAD"].includes(i.symbol)).map(i => ({ value: i.symbol, label: i.symbol }))} /></Field>
        <Field><FieldLabel>订单类型</FieldLabel><MobileSelect label="订单类型" value={type} onChange={v => edit(setType, v)} items={orderTypes} /></Field></>}
      {fields.map(([label, value, setter], i) => <Field key={label}><FieldLabel htmlFor={`trade-field-${i}`}>{label}</FieldLabel><Input id={`trade-field-${i}`} inputMode="decimal" autoComplete="off" value={value} disabled={busy || request.current !== undefined} onChange={e => edit(setter, e.target.value)} /></Field>)}
      <p className="more-description">风险、点差和偏离需明确填写。修改时留空保留原值，填 0 清除 SL/TP。请先核对模拟账户与当前报价。</p>
      <Button disabled={busy || !online} onClick={() => void perform(async () => {
        if (!request.current) {
          const instrument = account.snapshot.instruments?.find(i => i.symbol === symbol);
          if (!instrument) throw new Error("缺少券商合约规则");
          if (!Number.isFinite(Number(minutes)) || Number(minutes) <= 0) throw new Error("有效分钟需大于 0");
          const intent: Intent = { action, symbol, rule_version: instrument.version, max_spread: spread, max_deviation: deviation, max_loss_usd: loss,
            ...(action === "open" ? { order_type: type, lots, price, sl, ...(tp ? { tp } : {}) } : {}),
            ...(order ? { ticket: order.ticket, expected_order_hash: order.expected_order_hash } : {}),
            ...(action === "close" ? { lots } : {}),
            ...(action === "modify" ? { ...(sl === "0" ? { protection_policy: "explicit_clear_sl_demo_v1" } : {}), ...(sl ? { sl } : {}), ...(tp ? { tp } : {}), ...(price ? { price } : {}) } : {}),
          };
          request.current = { account_id: account.id, expected_version: 0, idempotency_key: keys.current.save,
            spec: { title: `${actions[action]} ${symbol}`, expires_at: Date.now() + Number(minutes) * 60_000,
              max_account_risk_usd: risk, steps: [{ id: "manual", intent }] } };
        }
        const saved = await trading.save(request.current); setPlan(saved); changed();
        const preview = await trading.preview(account.id, saved.id);
        if (preview.issues.length) throw new Error(preview.issues.join("、"));
      })}>{busy ? "正在预检…" : "保存并审阅"}</Button>
      {request.current !== undefined && <Button variant="outline" disabled={busy} onClick={() => { request.current = undefined; keys.current.save = crypto.randomUUID(); redraw(n => n + 1); }}>重新填写意图</Button>}
    </FieldGroup> : <>
      <PlanSummary spec={plan.spec} />
      <p className="more-description">确认后提交版本 {plan.version}。受理后请查看券商结果；网络超时使用同一请求查询，不重新创建订单。</p>
      {!result && <Button disabled={busy || !online} onClick={() => void perform(async () => {
        if (!approvalDone.current) {
          const preview = await trading.preview(account.id, plan.id);
          if (preview.issues.length) throw new Error(preview.issues.join("、"));
          await trading.approve(account.id, plan, keys.current.approve);
          approvalDone.current = true;
        }
        const command = await trading.submit(account.id, plan, "manual", keys.current.submit);
        setResult(`${phases[command.state] || command.state} · ${command.id}`);
        dirty.current = false; stateChanged(false, false); changed();
      })}>{busy ? "提交中…" : "确认模拟交易 / 查询同一请求"}</Button>}
    </>}
    {result && <p role="status">{result}</p>}
    {error && <p role="alert" className="mobile-inline-error">{error}</p>}
  </div>;
}
