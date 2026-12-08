import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Field, FieldGroup, FieldLabel } from "../components/ui/field";
import { displayTime } from "../displayTime";
import { price as formatPrice } from "./format";
import MobileSelect from "../MobileSelect";
import { PlanSummary } from "./TradingPlanSheet";
import { accountMode, actions, orderTypes, phases, trading, type Account, type Intent, type Order, type Plan } from "./trading";

export default function TradingOrderSheet({ account, order, action = "open", online, executable, changed, stateChanged }: {
  account: Account; order?: Order; action?: Intent["action"]; online: boolean; executable: boolean; changed(): void;
  stateChanged(dirty: boolean, busy: boolean): void;
}) {
  const instruments = (account.snapshot.instruments || []).filter(i => ["EURUSD", "XAUUSD", "USDCAD"].includes(i.symbol));
  const [symbol, setSymbol] = useState(order?.symbol || instruments[0]?.symbol || "");
  const [stage, setStage] = useState<"order" | "risk">(action === "cancel" ? "risk" : "order");
  const stageTitle = useRef<HTMLHeadingElement>(null);
  const previousStage = useRef(stage);
  useEffect(() => {
    if (stage !== previousStage.current) stageTitle.current?.focus();
    previousStage.current = stage;
  }, [stage]);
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
  const submitAttempted = useRef(false);
  function edit(setter: (v: string) => void, value: string) { setter(value); dirty.current = true; stateChanged(true, false); }
  async function perform(fn: () => Promise<void>) {
    if (busy || !online) return;
    setBusy(true); stateChanged(dirty.current, true); setError("");
    try { await fn(); } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); stateChanged(dirty.current, false); }
  }
  async function saveForReview() {
    if (!request.current) {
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
  }
  const locked = busy || request.current !== undefined;
  const instrument = instruments.find(i => i.symbol === symbol);
  const quote = account.snapshot.quotes?.[symbol];
  function field(id: string, label: string, value: string, setter: (v: string) => void, required = true) {
    return <Field><FieldLabel htmlFor={id}>{label}</FieldLabel><Input id={id} inputMode="decimal"
      autoComplete="off" pattern="[0-9]{1,18}(\.[0-9]{1,10})?" title="请输入十进制数，最多 10 位小数" required={required} value={value} disabled={locked} onChange={e => edit(setter, e.target.value)} /></Field>;
  }
  return <div className="mobile-trading">
    <div className="trading-context"><strong>{actions[action]}{order && ` · ${order.symbol}`}</strong>
      <small>{account.identity.currency} {accountMode(account)}账户 {account.identity.login}{order && ` · #${order.ticket}`}</small></div>
    {!plan ? <form className="trading-form" onSubmit={e => {
      e.preventDefault();
      if (stage === "order") {
        if (action === "modify" && !price && !sl && !tp) { setError("请填写至少一项修改。"); return; }
        if (action === "modify" && account.identity.environment === "live" && sl && Number(sl) === 0) {
          setError("实盘持仓须保留止损。"); return;
        }
        setError(""); setStage("risk"); return;
      }
      void perform(saveForReview);
    }}>
      <h3 ref={stageTitle} tabIndex={-1}>{stage === "order" ? "交易内容" : "风险限制"}</h3>
      {stage === "order" ? <FieldGroup>
        {action === "open" && <>
          <div className="trading-field-pair"><Field><FieldLabel htmlFor="trade-symbol">品种</FieldLabel><MobileSelect id="trade-symbol" disabled={locked} label="交易品种" value={symbol} onChange={v => edit(setSymbol, v)} items={instruments.map(i => ({ value: i.symbol, label: i.symbol }))} /></Field>
          <Field><FieldLabel htmlFor="trade-type">订单类型</FieldLabel><MobileSelect id="trade-type" disabled={locked} label="订单类型" value={type} onChange={v => edit(setType, v)} items={orderTypes} /></Field></div>
          {quote && <p className="more-description">Bid {formatPrice(quote.bid)} · Ask {formatPrice(quote.ask)} · {quote.observed_at ? displayTime(quote.observed_at, true) : "时间未知"}</p>}
        </>}
        {(action === "open" || action === "close") && <>
          {field("trade-lots", "手数", lots, setLots)}
          {action === "close" && <p className="more-description">当前 {order?.lots} 手。填入较小的手数可部分平仓。</p>}
        </>}
        {(action === "open" || action === "modify") && <>
          {field("trade-price", action === "open" && ["buy", "sell"].includes(type) ? "市价参考" : "订单价格", price, setPrice, action === "open")}
          <div className="trading-field-pair">{field("trade-sl", "止损", sl, setSl, action === "open")}
            {field("trade-tp", action === "open" ? "止盈（选填）" : "止盈", tp, setTp, false)}</div>
          {action === "modify" && <p className="more-description">留空保留原值。{account.identity.environment === "live" ? "实盘须保留止损，止盈填 0 可清除。" : "止损或止盈填 0 会清除该项保护。"}</p>}
        </>}
        <Button type="submit" disabled={busy || !online}>下一步：风险限制</Button>
      </FieldGroup> : <FieldGroup>
        <p className="more-description">{symbol}{action === "open" && ` · ${orderTypes.find(t => t.value === type)?.label}`}{(action === "open" || action === "close") && ` · ${lots} 手`}</p>
        {account.identity.currency === "CHF" && <p className="more-description">风险上限以 USD 填写，按券商 USDCHF Bid 换算。汇率过期时暂停新增风险。</p>}
        <div className="trading-field-pair">{field("trade-loss", "单步风险上限 USD", loss, setLoss)}
          {field("trade-risk", "账户累计风险上限 USD", risk, setRisk)}</div>
        <div className="trading-field-pair">{field("trade-spread", "最大点差", spread, setSpread)}
          {field("trade-deviation", "最大成交偏离", deviation, setDeviation)}</div>
        <p className="more-description">点差和成交偏离均按品种的价格单位填写。</p>
        {field("trade-expiry", "有效分钟", minutes, setMinutes)}
        <div className="trading-form-actions">
          {action !== "cancel" && <Button type="button" variant="outline" disabled={locked} onClick={() => { setError(""); setStage("order"); }}>上一步</Button>}
          <Button type="submit" disabled={busy || !online}>{busy ? "正在预检…" : "保存并审阅"}</Button>
        </div>
        {request.current !== undefined && <Button type="button" variant="outline" disabled={busy} onClick={() => { request.current = undefined; keys.current.save = crypto.randomUUID(); redraw(n => n + 1); }}>重新填写意图</Button>}
      </FieldGroup>}
    </form> : <>
      <PlanSummary spec={plan.spec} />
      <p className="more-description">{executable ? `确认后提交版本 ${plan.version}。受理后请查看券商结果。` : "草稿已保存，当前账户尚不能执行。可稍后从计划页审阅。"}</p>
      {!result && executable && <Button disabled={busy || !online} onClick={() => void perform(async () => {
        if (!approvalDone.current) {
          const preview = await trading.preview(account.id, plan.id);
          if (preview.issues.length) throw new Error(preview.issues.join("、"));
          await trading.approve(account.id, plan, keys.current.approve);
          approvalDone.current = true;
        }
        submitAttempted.current = true;
        const command = await trading.submit(account.id, plan, "manual", keys.current.submit);
        setResult(`${phases[command.state] || command.state} · ${command.id}`);
        dirty.current = false; stateChanged(false, false); changed();
      })}>{busy ? "提交中…" : submitAttempted.current ? "查询同一请求" : `确认${accountMode(account)}交易`}</Button>}
    </>}
    {result && <p role="status">{result}</p>}
    {error && <p role="alert" className="mobile-inline-error">{error}</p>}
  </div>;
}
