import { useEffect, useRef, useState } from "react";
import { ArrowDownToLine, LayoutTemplate } from "lucide-react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Field, FieldLabel } from "../components/ui/field";
import MobileSelect from "../MobileSelect";
import { displayTime } from "../displayTime";
import { price as formatPrice } from "./format";
import { PlanSummary } from "./TradingPlanSheet";
import PositionRules, { exitSteps, type Rule } from "./PositionRules";
import ScaleInRules, { addScale, type ScaleIn } from "./ScaleInRules";
import { bindRecipe, templateNeedsBinding } from "./recipeBinding";
import { EntryCheck, EntryGroup, EntryRow, EntrySectionHead } from "./EntryRows";
import { trading, accountMode, type Account, type Plan, type Recipe, type Spec, type Step } from "./trading";

const symbols = ["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"];
const defaults: Record<string, { spread: string; deviation: string }> = {
  EURUSD: { spread: "0.00030", deviation: "0.00020" },
  XAUUSD: { spread: "1.50", deviation: "1.00" },
  USDCAD: { spread: "0.00035", deviation: "0.00020" },
  BTCUSD: { spread: "75", deviation: "50" },
};
const pendingSide: Record<string, string> = {
  buy_limit: "回落买入", buy_stop: "突破买入", sell_limit: "反弹卖出", sell_stop: "跌破卖出",
};
const hoursOptions = ["1", "4", "12", "24", "48", "72"];
const dayOptions = ["1", "3", "7", "14", "30"];

function pendingType(side: "buy" | "sell", target: string, quote?: { bid: string; ask: string }) {
  if (!quote || !target) return "";
  const market = Number(side === "buy" ? quote.ask : quote.bid);
  const value = Number(target);
  if (!Number.isFinite(market) || !Number.isFinite(value) || value <= 0 || value === market) return "";
  if (side === "buy") return value < market ? "buy_limit" : "buy_stop";
  return value > market ? "sell_limit" : "sell_stop";
}

function pendingPhrase(type: string, target: string) {
  if (!target || !pendingSide[type]) return "";
  if (type === "buy_limit") return `价格回落到 ${target} 时买入`;
  if (type === "buy_stop") return `价格突破 ${target} 时买入`;
  if (type === "sell_limit") return `价格反弹到 ${target} 时卖出`;
  return `价格跌破 ${target} 时卖出`;
}

function templateSide(recipe?: Recipe) {
  const first = recipe?.body.steps[0];
  const side = first?.module === "entry" ? first.intent.order_type : "";
  if (!side) return undefined;
  if (side.startsWith("buy")) return "buy";
  if (side.startsWith("sell")) return "sell";
  return undefined;
}

function templateThreshold(step?: Step) {
  return step?.condition?.threshold ? `${step.condition.threshold}R` : "?R";
}

function guardSummary(recipe?: Recipe) {
  const step = recipe?.body.steps.find(s => s.module === "protection" && s.intent.sl_policy === "entry_break_even_v1");
  return step ? `${templateThreshold(step)} 保本` : "未设置";
}

function addSummary(recipe?: Recipe) {
  const step = recipe?.body.steps.find(s => s.module === "add");
  return step ? `${templateThreshold(step)} 加 ${step.intent.lots ?? "…"} 手` : "未设置";
}

function exitSummary(recipe?: Recipe) {
  const steps = recipe?.body.steps.filter(s => s.module === "exit" && s.intent.action === "close") ?? [];
  if (!steps.length) return "未设置";
  return steps.map(step => step.intent.close_remaining
    ? `${templateThreshold(step)} 平清余仓`
    : `${templateThreshold(step)} 平原仓 ${Math.round(Number(step.intent.original_fraction || 0) * 100)}%`).join(" · ");
}

function templateSummary(recipe?: Recipe) {
  return [guardSummary(recipe), exitSummary(recipe)].join(" · ");
}

export default function PlanEntrySheet({ account, templateStart, initialTemplate, onTemplateStartDone, online, changed, stateChanged }: {
  account: Account; templateStart?: boolean; initialTemplate?: Recipe; onTemplateStartDone?(template?: Recipe): void;
  online: boolean; changed(): void;
  stateChanged(dirty: boolean, busy: boolean): void;
}) {
  const instruments = (account.snapshot.instruments || []).filter(i => symbols.includes(i.symbol));
  const initialSide = templateSide(initialTemplate) ?? "buy";
  const initialBound = initialTemplate && !templateNeedsBinding(initialTemplate)
    ? bindRecipe(initialTemplate, initialSide) : undefined;
  const boundTemplate = typeof initialBound === "object" ? initialBound : undefined;
  const [choosingTemplate, setChoosingTemplate] = useState(!!templateStart);
  const [templates, setTemplates] = useState<Recipe[]>();
  const [templateMessage, setTemplateMessage] = useState("");
  const [templateBusy, setTemplateBusy] = useState(false);
  const [pickedTemplate, setPickedTemplate] = useState("");
  const [recipe, setRecipe] = useState<Recipe | undefined>(initialTemplate);
  const [symbol, setSymbol] = useState(instruments[0]?.symbol || "EURUSD");
  const [mode, setMode] = useState<"pending" | "capture">("pending");
  const [side, setSide] = useState<"buy" | "sell">(initialSide);
  const [target, setTarget] = useState("");
  const [pendingKind, setPendingKind] = useState("auto");
  const [sl, setSl] = useState("");
  const [tp, setTp] = useState("");
  const [lots, setLots] = useState("");
  const [hours, setHours] = useState("24");
  const [days, setDays] = useState("7");
  const [timeframe, setTimeframe] = useState("H4");
  const [chase, setChase] = useState("");
  const [loss, setLoss] = useState("10");
  const [risk, setRisk] = useState("50");
  const [spread, setSpread] = useState(defaults[symbol]?.spread || "");
  const [deviation, setDeviation] = useState(defaults[symbol]?.deviation || "");
  const [rules, setRules] = useState<Rule[]>(boundTemplate?.rules ?? []);
  const [scale, setScale] = useState<ScaleIn | undefined>(boundTemplate?.scale);
  const [stage, setStage] = useState<"form" | "review">("form");
  const [plan, setPlan] = useState<Plan>();
  const [result, setResult] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const keys = useRef({ save: crypto.randomUUID(), approve: crypto.randomUUID(), submit: crypto.randomUUID(),
    version: -1, request: undefined as { account_id: string; expected_version: number; idempotency_key: string; spec: Spec } | undefined });
  const editVersion = useRef(0);
  const dirty = useRef(false);
  const quote = account.snapshot.quotes?.[symbol];
  const instrument = instruments.find(i => i.symbol === symbol);
  const captureSource = account.capture_sources?.[symbol];
  const capture = mode === "capture";
  const hasRecentQuote = !!quote && Date.now() - quote.observed_at <= 15_000;
  const derived = pendingKind === "auto" ? pendingType(side, target, hasRecentQuote ? quote : undefined)
    : `${side}_${pendingKind}`;
  const phrase = pendingPhrase(derived, target);
  const selectedTemplate = templates?.find(item => item.template_id === pickedTemplate);

  useEffect(() => {
    if (!choosingTemplate || templates !== undefined) return;
    let active = true;
    setTemplateBusy(true);
    setTemplateMessage("");
    void trading.templates(account.id, 0).then(page => {
      if (active) {
        setTemplates(page.items);
        setPickedTemplate(current => current || page.items[0]?.template_id || "");
      }
    }).catch(e => {
      if (active) setTemplateMessage(errorMessage(e));
    }).finally(() => {
      if (active) setTemplateBusy(false);
    });
    return () => { active = false; };
  }, [choosingTemplate, templates, account.id]);

  function touch() {
    editVersion.current += 1;
    dirty.current = true;
    stateChanged(true, false);
  }

  function edit<T>(setter: (value: T) => void, value: T) {
    setter(value);
    touch();
  }

  function chooseTemplate(item: Recipe) {
    if (templateNeedsBinding(item)) {
      setTemplateMessage("该模板需要绑定已有持仓，请从订单或计划页套用");
      return;
    }
    const nextSide = templateSide(item) ?? side;
    const bound = bindRecipe(item, nextSide);
    if (typeof bound === "string") {
      setTemplateMessage(bound);
      return;
    }
    setTemplateMessage("");
    if (onTemplateStartDone) {
      onTemplateStartDone(item);
      return;
    }
    setSide(nextSide);
    setRecipe(item);
    setRules(bound.rules);
    setScale(bound.scale);
    setChoosingTemplate(false);
    touch();
  }

  async function saveForReview() {
    if (!instrument) throw new Error("缺少券商合约规则");
    setError("");
    if (!(Number(lots) > 0)) throw new Error(capture ? "请填写手数上限" : "请填写手数");
    if (capture) {
      if (!captureSource) throw new Error("此品种没有唯一可用的自建行情源");
      if (!(Number(chase) > 0)) throw new Error("请填写最大追入距离（ATR 倍数）");
    } else {
      if (!(Number(target) > 0)) throw new Error("请填写挂单目标价");
      if (!(Number(sl) > 0)) throw new Error("请填写初始止损");
    }
    if (!capture && !derived) throw new Error("请选择挂单方式");
    for (const [label, value] of [["单步风险上限", loss], ["账户累计风险上限", risk], ["最大点差", spread], ["最大成交偏离", deviation]])
      if (!(Number(value) > 0)) throw new Error(label + "须大于 0");
    if (!(Number(hours) > 0) || !(Number(days) > 0)) throw new Error("有效期须大于 0");
    const now = Date.now();
    const deadline = now + Number(hours) * 3600000;
    const until = now + Number(days) * 86400000;
    let spec: Spec;
    if (capture) {
      if (until <= deadline && rules.length) throw new Error("管理天数须覆盖挂单有效期");
      const exits = exitSteps(rules, { symbol, rule_version: instrument.version, max_spread: spread,
        max_deviation: deviation, max_loss_usd: loss }, "entry");
      spec = {
        title: `${symbol} · ${timeframe} 回撤做空`,
        expires_at: exits.length ? until : deadline,
        ...(exits.length ? { entry_deadline: deadline } : {}),
        max_account_risk_usd: risk, notify_ntfy: true,
        steps: [{
          id: "entry",
          condition: { kind: "candle_capture", source: "candle_capture_v1",
            capture: { ...captureSource!, timeframe, max_chase_atr: chase } },
          intent: { action: "open", symbol, rule_version: instrument.version, max_spread: spread,
            max_deviation: deviation, max_loss_usd: loss, order_type: "sell_stop", lots,
            sizing: "risk_budget_usd_v1", entry_policy: "candle_capture_v1" },
        }, ...exits],
      };
    } else {
      if (until <= deadline) throw new Error("管理天数须覆盖挂单有效期");
      const intent = { action: "open" as const, symbol, rule_version: instrument.version, order_type: derived,
        lots, price: target, sl, ...(tp ? { tp } : {}), max_spread: spread, max_deviation: deviation, max_loss_usd: loss };
      const exits = exitSteps(rules, { symbol, rule_version: instrument.version, max_spread: spread,
        max_deviation: deviation, max_loss_usd: loss }, "entry");
      spec = {
        schema_version: 2,
        title: recipe ? `${symbol} · ${recipe.name}` : `${symbol} · ${side === "buy" ? "买入" : "卖出"}挂单`,
        entry_deadline: deadline, expires_at: until, max_account_risk_usd: risk, notify_ntfy: true,
        steps: [{ id: "entry", module: "entry", intent }],
      };
      for (const row of exits) spec.steps.push({ ...row, module: row.intent.action === "modify" ? "protection" : "exit" });
      if (scale) addScale(spec, "entry", { symbol, order_type: side, open_price: target, position: { initial_sl: sl } },
        scale, instrument.version, spread, deviation, loss);
      if (recipe) {
        const bound = recipe.body.steps[0]?.module === "entry" ? spec.steps : exits;
        spec.template_source = { template_id: recipe.template_id, version: recipe.version, instances: [bound.map(s => s.id)] };
      }
    }
    if (keys.current.version !== editVersion.current || !keys.current.request) {
      keys.current.version = editVersion.current;
      keys.current.save = crypto.randomUUID();
      keys.current.approve = crypto.randomUUID();
      keys.current.submit = crypto.randomUUID();
      keys.current.request = { account_id: account.id, expected_version: 0,
        idempotency_key: keys.current.save, spec };
    }
    const saved = await trading.save(keys.current.request);
    setPlan(saved);
    const preview = await trading.previewEntry(account.id, saved.id);
    if (preview.issues.length) {
      throw new Error(preview.steps?.find(s => s.error?.message)?.error?.message || preview.issues.join("、"));
    }
    setStage("review");
    dirty.current = false;
    stateChanged(false, false);
    changed();
  }

  async function approve() {
    if (!plan) return;
    const approved = await trading.approveEntry(account.id, plan, keys.current.approve);
    setPlan(approved);
    changed();
  }

  async function enable() {
    if (!plan) return;
    const activated = await trading.control(account.id, plan, "activate", keys.current.submit);
    setPlan(activated);
    setResult("值守已启动，可在计划页查看进度");
    changed();
  }

  async function perform(fn: () => Promise<void>) {
    if (busy || !online) return;
    setBusy(true);
    stateChanged(dirty.current, true);
    setError("");
    try { await fn(); } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); stateChanged(dirty.current, false); }
  }

  function field(id: string, label: string, value: string, setter: (value: string) => void, required = true) {
    return <Field><FieldLabel htmlFor={id}>{label}</FieldLabel><Input id={id} inputMode="decimal" autoComplete="off"
      pattern="[0-9]{1,18}(\.[0-9]{1,10})?" title="请输入十进制数，最多 10 位小数" required={required}
      value={value} disabled={busy} onChange={e => edit(setter, e.target.value)} /></Field>;
  }

  if (choosingTemplate) {
    return <div className="mobile-trading">
      {templateMessage && <p role="alert" className="mobile-inline-error">{templateMessage}</p>}
      <section className="trading-entry-section">
        <EntrySectionHead title="我的模板" action={
          <Button type="button" variant="plain" disabled={templateBusy} onClick={() => {
            setTemplateMessage("");
            if (onTemplateStartDone) onTemplateStartDone();
            else setChoosingTemplate(false);
          }}>手填新计划</Button>
        } />
        <EntryGroup>
          {templates?.map(item => {
            const needs = templateNeedsBinding(item);
            return <EntryRow key={item.template_id} icon={LayoutTemplate} title={item.name}
              hint={[templateSummary(item), needs ? "需绑定已有持仓" : ""].filter(Boolean).join(" · ")}
              selected={pickedTemplate === item.template_id}
              end={<EntryCheck on={pickedTemplate === item.template_id} />}
              onClick={() => { setPickedTemplate(item.template_id); setTemplateMessage(""); }} />;
          })}
          {templates?.length === 0 && <EntryRow icon={LayoutTemplate} title="暂无可用模板" hint="从已批准计划详情保存模板" />}
          {templates === undefined && <EntryRow icon={LayoutTemplate} title={templateBusy ? "正在读取模板…" : "暂无可用模板"}
            hint={templateBusy ? undefined : "从已批准计划详情保存模板"} />}
        </EntryGroup>
      </section>
      {selectedTemplate && <section className="trading-entry-section">
        <EntrySectionHead title="将创建" />
        <EntryGroup>
          <EntryRow icon={ArrowDownToLine} title="新入场" hint="重新选择本次的方向、价格和风险" />
          <EntryRow title={`保护 · ${guardSummary(selectedTemplate)}`} />
          <EntryRow title={`加仓 · ${addSummary(selectedTemplate)}`} />
          <EntryRow title={`平仓 · ${exitSummary(selectedTemplate)}`} />
        </EntryGroup>
      </section>}
      <div className="mobile-sheet-actions">
        <Button type="button" disabled={templateBusy || !selectedTemplate || templateNeedsBinding(selectedTemplate)}
          onClick={() => { if (selectedTemplate) chooseTemplate(selectedTemplate); }}>使用模板</Button>
      </div>
    </div>;
  }

  if (stage === "review" && plan) {
    return <div className="mobile-trading">
      <div className="trading-context"><strong>审阅交易计划</strong><small>{account.identity.currency} {accountMode(account)}账户 · {symbol}</small></div>
      <PlanSummary spec={plan.spec} />
      {!result && <p className="more-description">
        {plan.approved_version ? "已批准。启动值守后，OMS 会按批准的规则等待执行条件。"
          : "批准后锁定本版规则。可稍后在计划页启动值守。"}
      </p>}
      {!result && <div className="trading-form-actions">
        {plan.approved_version
          ? <Button disabled={busy || !online} onClick={() => void perform(enable)}>启动值守</Button>
          : <>
            <Button disabled={busy || !online} onClick={() => void perform(approve)}>批准计划</Button>
            <Button type="button" variant="outline" disabled={busy}
              onClick={() => { setStage("form"); dirty.current = true; stateChanged(true, false); }}>返回修改</Button>
          </>}
      </div>}
      {result && <p role="status">{result}</p>}
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    </div>;
  }

  return <div className="mobile-trading">
    <div className="trading-context">
      <h3>{capture ? "条件值守 · 回撤做空" : "动态挂单"}</h3>
      <small>{account.identity.currency} {accountMode(account)}账户 · 挂单入场 · 成交后托管</small>
    </div>
    <form className="trading-form" onSubmit={e => { e.preventDefault(); void perform(saveForReview); }}>
      {recipe && <p className="trading-review">已套用模板：<strong>{recipe.name}</strong> · v{recipe.version}
        <Button type="button" variant="plain" disabled={busy}
          onClick={() => { setRecipe(undefined); setRules([]); setScale(undefined); touch(); }}>清除模板</Button></p>}
      <Field><FieldLabel htmlFor="plan-symbol">品种</FieldLabel><MobileSelect id="plan-symbol" disabled={busy} label="交易品种"
          value={symbol} onChange={v => {
            edit(setSymbol, v);
            setTarget(""); setSl(""); setTp(""); setLots("");
            setSpread(defaults[v]?.spread || ""); setDeviation(defaults[v]?.deviation || "");
            setRecipe(undefined); setRules([]); setScale(undefined);
          }} items={instruments.map(i => ({ value: i.symbol, label: i.symbol }))} /></Field>
      <Field><FieldLabel htmlFor="plan-mode">入场方式</FieldLabel><MobileSelect id="plan-mode" disabled={busy || !!recipe}
          label="入场方式" value={mode} onChange={v => {
            edit(setMode, v as "pending" | "capture");
            if (v === "capture") { setRecipe(undefined); setRules([]); setScale(undefined); }
            setStage("form");
          }} items={[{ value: "pending", label: "挂单入场" }, { value: "capture", label: "条件值守 · 回撤做空" }]} /></Field>
      {capture ? <>
        <div className="trading-field-pair">
          <Field><FieldLabel htmlFor="plan-timeframe">周期</FieldLabel><MobileSelect id="plan-timeframe" disabled={busy}
            label="回撤周期" value={timeframe} onChange={v => edit(setTimeframe, v)}
            items={[...(account.identity.environment === "demo" ? ["M1"] : []), "H4", "D1"].map(v => ({ value: v, label: v }))} /></Field>
          {field("plan-chase", "最大追入距离（ATR 倍数）", chase, setChase)}
        </div>
        <p className="more-description">前一根收盘低点下方挂空，高点上方止损，两侧各留 0.3 × ATR14。
          {timeframe === "M1" && " M1 仅用于模拟账户快速验收。"} {!captureSource && " 此品种没有唯一可用的自建行情源。"}</p>
        <div className="trading-field-pair">
          {field("plan-lots", "手数上限", lots, setLots)}
          <Field><FieldLabel htmlFor="plan-side">方向</FieldLabel><MobileSelect id="plan-side" disabled label="交易方向"
            value="sell" onChange={() => {}} items={[{ value: "sell", label: "卖出 · 回撤做空" }]} /></Field>
        </div>
      </> : <>
        <div className="trading-field-pair">
          <Field><FieldLabel htmlFor="plan-side">方向</FieldLabel><MobileSelect id="plan-side" disabled={busy} label="交易方向"
            value={side} onChange={v => {
              const next = v as "buy" | "sell";
              edit(setSide, next);
              if (recipe) {
                const expected = templateSide(recipe);
                if (expected && expected !== next) {
                  setRecipe(undefined); setRules([]); setScale(undefined);
                }
              }
            }} items={[{ value: "buy", label: "买入" }, { value: "sell", label: "卖出" }]} /></Field>
          {field("plan-target", "挂单目标价", target, setTarget)}
        </div>
        <Field><FieldLabel htmlFor="plan-pending-kind">挂单方式</FieldLabel>
          <MobileSelect id="plan-pending-kind" label="挂单方式" disabled={busy} value={pendingKind}
            onChange={v => edit(setPendingKind, v)} items={[
              { value: "auto", label: "按报价判断" },
              { value: "limit", label: pendingSide[`${side}_limit`] },
              { value: "stop", label: pendingSide[`${side}_stop`] },
            ]} />
        </Field>
        <div className="trading-field-pair">
          {field("plan-sl", "初始止损（必填）", sl, setSl)}
          {field("plan-tp", "止盈（选填）", tp, setTp, false)}
        </div>
        <div className="trading-field-pair">
          {field("plan-lots", "手数", lots, setLots)}
        </div>
      </>}
      <div className="plan-entry-callout" aria-live="polite">
        <strong>{capture ? `条件值守 · ${timeframe} 前低下方自动挂空` : "挂单方式"}</strong>
        {capture ? <p>前一根收盘低点下方挂空，高点上方止损，两侧各留 0.3 × ATR14。
          {timeframe === "M1" && " M1 仅用于模拟账户快速验收。"} {!captureSource && " 此品种没有唯一可用的自建行情源。"}</p>
          : <p>{phrase || (hasRecentQuote ? "填写方向与目标价，或手动选择挂单方式。" : "暂无最新报价，请手动选择挂单方式。")}</p>}
        {hasRecentQuote && quote && <small>Bid {formatPrice(quote.bid)} · Ask {formatPrice(quote.ask)} · {quote.observed_at ? displayTime(quote.observed_at, true) : "时间未知"}</small>}
      </div>
      <div className="trading-field-pair">
        <Field><FieldLabel htmlFor="plan-hours">挂单有效（小时）</FieldLabel><MobileSelect id="plan-hours" disabled={busy} label="挂单有效小时"
          value={hours} onChange={v => edit(setHours, v)} items={hoursOptions.map(v => ({ value: v, label: v + " 小时" }))} /></Field>
        <Field><FieldLabel htmlFor="plan-days">成交后管理天数</FieldLabel><MobileSelect id="plan-days" disabled={busy} label="成交后管理天数"
          value={days} onChange={v => edit(setDays, v)} items={dayOptions.map(v => ({ value: v, label: v + " 天" }))} /></Field>
      </div>
      <details className="trading-history" open={rules.length > 0 || !!scale}>
        <summary>成交后管理（可选）</summary>
        <PositionRules fixed rules={rules} disabled={busy} change={v => { setRules(v); touch(); }} />
        {!capture && <ScaleInRules key={symbol + side + String(!!scale)} order={{ symbol, order_type: side, open_price: target, position: { initial_sl: sl } }}
          disabled={busy} valueAtStart={scale} change={v => { setScale(v); touch(); }} />}
      </details>
      <h3>风险限制</h3>
      <p className="more-description">{symbol} · {capture ? `${timeframe} 回撤做空` : `${side === "buy" ? "买入" : "卖出"}挂单`} · {lots || "—"} 手{recipe ? " · 模板规则" : ""}</p>
      {account.identity.currency === "CHF" && symbol !== "BTCUSD" && <p className="more-description">风险上限以 USD 填写，按券商 USDCHF Bid 换算。</p>}
      <div className="trading-field-pair">
        {field("plan-loss", "单步风险上限 USD", loss, setLoss)}
        {field("plan-risk", "账户累计风险上限 USD", risk, setRisk)}
      </div>
      <div className="trading-field-pair">
        {field("plan-spread", "最大点差", spread, setSpread)}
        {field("plan-deviation", "最大成交偏离", deviation, setDeviation)}
      </div>
      <div className="mobile-sheet-actions">
        <Button type="submit" disabled={busy || !online || (capture ? !captureSource || !(Number(chase) > 0) : !derived)}>
          {busy ? "正在预检…" : "保存并审阅"}
        </Button>
      </div>
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    </form>
  </div>;
}
