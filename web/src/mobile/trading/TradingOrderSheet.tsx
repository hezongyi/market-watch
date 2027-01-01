import { useTradingEnvironment } from "./environment";
import { TradingCard } from "./EntryRows";
import { AccountIdentity } from "./AccountIdentity";
import { confirmInitial } from "./trading";
import ScaleInRules, {addScale,type ScaleIn} from "./ScaleInRules";
import PlanTemplates from "./PlanTemplates";
import type { Spec, Recipe } from "./trading";
import ManualReview, { requiresImpactCheck } from "./ManualReview";
import type { ManualImpact } from "./trading";
import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Field, FieldGroup, FieldLabel } from "../components/ui/field";
import { displayTime } from "../displayTime";
import { displayDecimal, price as formatPrice } from "./format";
import PositionRules, { exitSteps, type Rule } from "./PositionRules";
import MobileSelect from "../MobileSelect";
import { PlanSummary } from "./TradingPlanSheet";
import { accountMode, actions, orderTypes, phases, type Account, type Intent, type Order, type Plan } from "./trading";

export default function TradingOrderSheet({ account, order, manage, action = "open", initialType, online, executable, changed, stateChanged }: {
  account: Account; order?: Order; manage?: boolean; action?: Intent["action"]; initialType?: string; online: boolean; executable: boolean; changed(): void;
  stateChanged(dirty: boolean, busy: boolean): void;
}) {
  const { trading, now: businessNow } = useTradingEnvironment();
  const instruments = (account.snapshot.instruments || []).filter(i => ["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"].includes(i.symbol));
  const [symbol, setSymbol] = useState(order?.symbol || instruments[0]?.symbol || "");
  const [stage, setStage] = useState<"order" | "risk">(action === "cancel" ? "risk" : "order");
  const stageTitle = useRef<HTMLHeadingElement>(null);
  const previousStage = useRef(stage);
  useEffect(() => {
    if (stage !== previousStage.current) stageTitle.current?.focus();
    previousStage.current = stage;
  }, [stage]);
  const [type, setType] = useState(initialType || "buy"), [lots, setLots] = useState(order?.lots ? displayDecimal(order.lots,2) : "");
  const [price, setPrice] = useState(""), [sl, setSl] = useState(""), [tp, setTp] = useState("");
  const [spread, setSpread] = useState(""), [deviation, setDeviation] = useState("");
  const [loss, setLoss] = useState(""), [risk, setRisk] = useState("");
  const [timeframe, setTimeframe] = useState("H4"), [hours, setHours] = useState("24");
  const [chase, setChase] = useState("");
  const [target, setTarget] = useState<Plan["watch"]>();
  const capture = action === "open" && type === "capture";
  const [rules, setRules] = useState<Rule[]>([]);
  const market=action==="open" && ["buy","sell"].includes(type);
  const [expanded,setExpanded]=useState(false);
  const [scale,setScale]=useState<ScaleIn>();
  const [recipe,setRecipe]=useState<Recipe>();
  const basis={symbol,order_type:type,open_price:price,position:{initial_sl:sl}};
  const [days, setDays] = useState("7");
  const source = account.capture_sources?.[symbol];
  const [minutes, setMinutes] = useState("30");
  const [impact,setImpact]=useState<ManualImpact>();
  const [accepted,setAccepted]=useState<string>();
  const checked=!!impact?.impact_digest && accepted===impact.impact_digest;
  const needsCheck=requiresImpactCheck(impact)&&!checked;
  const initialReviews=useRef<Record<string,string>>({});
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
        ...(action === "modify" ? { ...(sl ? { sl } : {}), ...(tp ? { tp } : {}), ...(price ? { price } : {}) } : {}),
      };
      if (capture && (!source || !(Number(chase) > 0))) throw new Error("请选择有效行情源并填写最大追入距离");
      const timed = capture || manage || market;
      const exits = timed ? exitSteps(rules, { symbol, rule_version: instrument.version, max_loss_usd: loss,
        max_spread: spread, max_deviation: deviation }, manage ? "holding" : "entry") : [];
      const now = businessNow(), deadline = now + Number(hours) * 3600000, until = now + Number(days) * 86400000;
      if ((exits.length || scale) && (!Number.isInteger(Number(days)) || Number(days) < 1 || (capture && until < deadline)))
        throw new Error("管理天数须为正整数，并覆盖入场期限");
      if(market && (exits.length||scale||recipe)){
        const spec:Spec={schema_version:2,title:symbol+" · "+(type==="buy"?"买入":"卖出")+"与持仓管理",
          entry_deadline:now+Math.round(Number(minutes)*60000),expires_at:until,max_account_risk_usd:risk,
          notify_ntfy:true,steps:[{id:"entry",module:"entry",intent}]};
        for(const row of exits)spec.steps.push({...row,module:row.intent.action==="modify"?"protection":"exit"});
        if(scale)addScale(spec,"entry",basis,scale,instrument.version,spread,deviation,loss);
        if(recipe){
          const bound=recipe.body.steps[0].module==="entry"?spec.steps:exits;
          spec.template_source={template_id:recipe.template_id,version:recipe.version,instances:[bound.map(s=>s.id)]};
        }
        request.current={account_id:account.id,expected_version:0,idempotency_key:keys.current.save,spec};
      }else request.current = manage && order ? { account_id: account.id, expected_version: 0, idempotency_key: keys.current.save,
        spec: { title: `${symbol} · 持仓托管 #${order.ticket}`, expires_at: until, notify_ntfy: true,
          attached: { ticket: order.ticket, symbol, expected_order_hash: order.expected_order_hash },
          max_account_risk_usd: risk, steps: exits } } : capture ? { account_id: account.id, expected_version: 0, idempotency_key: keys.current.save,
        spec: { title: `${symbol} · ${timeframe} 回撤做空`, expires_at: exits.length ? until : deadline, ...(exits.length ? {entry_deadline:deadline} : {}),
          max_account_risk_usd: risk, notify_ntfy: true, steps: [{ id: "entry",
            condition: { kind: "candle_capture", source: "candle_capture_v1", capture: { ...source, timeframe, max_chase_atr: chase } },
            intent: { action, symbol, rule_version: instrument.version, max_spread: spread, max_deviation: deviation,
              max_loss_usd: loss, order_type: "sell_stop", lots, sizing: "risk_budget_usd_v1", entry_policy: "candle_capture_v1" } }, ...exits] }
      } : { account_id: account.id, expected_version: 0, idempotency_key: keys.current.save,
        spec: { title: `${actions[action]} ${symbol}`, expires_at: businessNow() + Number(minutes) * 60_000,
          max_account_risk_usd: risk, steps: [{ id: "manual", intent }] } };
    }
    const saved = await trading.save(request.current); setPlan(saved); changed();
    const preview = await trading.preview(account.id, saved.id);
    setAccepted(undefined);setImpact(preview);
    setTarget(preview.steps?.[0]?.check?.target);
    if (preview.issues.length) throw new Error(preview.steps?.find(s => s.error?.message)?.error?.message || preview.issues.join("、"));
  }
  const locked = busy || request.current !== undefined;
  const instrument = instruments.find(i => i.symbol === symbol);
  const quote = account.snapshot.quotes?.[symbol];
  function field(id: string, label: string, value: string, setter: (v: string) => void, required = true) {
    return <Field><FieldLabel htmlFor={id}>{label}</FieldLabel><Input id={id} inputMode="decimal"
      autoComplete="off" pattern="[0-9]{1,18}(\.[0-9]{1,10})?" title="请输入十进制数，最多 10 位小数" required={required} value={value} disabled={locked} onChange={e => edit(setter, e.target.value)} /></Field>;
  }
  const remaining = order && action==="close" && Number(lots)>0 ? Number(order.lots)-Number(lots) : NaN;
  const level = (value:string) => Number(value)===0 ? "未设" : formatPrice(value);
  return <div className="mobile-trading order-operation">
    <AccountIdentity account={account} compact />
    {order && <TradingCard title={order.symbol+" · "+(orderTypes.find(t=>t.value===order.order_type)?.label ?? order.order_type)+" "+displayDecimal(order.lots,2)+" 手"}>
      <small>#{order.ticket} · {order.status==="pending"?"挂单":"入场"} {formatPrice(order.open_price)}</small>
      {action==="modify" && <small>当前止损 {level(order.sl)} · 止盈 {level(order.tp)}</small>}
      {action==="cancel" && <small>撤销这笔挂单，结果以券商回执为准。</small>}
      {remaining>=0 && <small aria-live="polite">本次平仓 {lots} 手 · 预计剩余 {displayDecimal(remaining.toFixed(10),2)} 手</small>}
    </TradingCard>}
    {!plan ? <form className="trading-form" onSubmit={e => {
      e.preventDefault();
      if (stage === "order") {
        if (!manage && action === "modify" && !price && !sl && !tp) { setError("请填写至少一项修改。"); return; }
        if ((action === "modify" || action === "open") && sl && Number(sl) <= 0) {
          setError("止损必须大于 0。"); return;
        }
        setError(""); setStage("risk"); return;
      }
      void perform(saveForReview);
    }}>
      <h3 ref={stageTitle} tabIndex={-1}>{stage === "order" ? "交易内容" : "风险限制"}</h3>
      {stage === "order" ? <FieldGroup>
        {action === "open" && <>
          <div className="trading-field-pair"><Field><FieldLabel htmlFor="trade-symbol">品种</FieldLabel><MobileSelect id="trade-symbol" disabled={locked} label="交易品种" value={symbol} onChange={v => {
            if (v !== symbol) {
              edit(setSymbol, v); setPrice(""); setSl(""); setTp(""); setSpread(""); setDeviation(""); setLots("");
              setRules([]);setScale(undefined);setRecipe(undefined); setChase("");
            }
          }} items={instruments.map(i => ({ value: i.symbol, label: i.symbol }))} /></Field>
          <Field><FieldLabel htmlFor="trade-type">订单类型</FieldLabel><MobileSelect id="trade-type" disabled={locked} label="订单类型" value={type} onChange={v => {edit(setType, v);setRules([]);setScale(undefined);setRecipe(undefined);}} items={[...orderTypes, { value: "capture", label: "回撤做空" }]} /></Field></div>
          {capture && <>
            <div className="trading-field-pair">{[["周期", timeframe, setTimeframe, [...(account.identity.environment === "demo" ? ["M1"] : []), "H4", "D1"]], ["入场期限", hours, setHours, ["12", "24"]]].map(([label, value, setter, values]) =>
              <Field key={String(label)}><FieldLabel>{String(label)}</FieldLabel><MobileSelect label={String(label)} disabled={locked} value={String(value)}
                onChange={v => edit(setter as typeof setHours, v)} items={(values as string[]).map(v => ({ value: v, label: label === "周期" ? v : v + " 小时" }))} /></Field>)}</div>
            <p className="more-description">前一根收盘低点下方挂空，高点上方止损。两侧各留 0.3 × ATR14。</p>
            {timeframe === "M1" && <p className="more-description">M1 仅用于模拟账户的快速验收；成交柱收盘后最多检查一次保护止损。</p>}
            {!source && <p role="alert">此品种没有唯一可用的自建行情源</p>}
            {field("trade-chase", "最大追入距离（ATR 倍数）", chase, setChase)}
          </>}
          {symbol === "BTCUSD" && quote && <p className="more-description">MT4 · 最小 {Number(instrument?.lot_min)} 手 · 点差 {Number((Number(quote.ask) - Number(quote.bid)).toFixed(8))} USD</p>}
          {capture && source?.composite_id.startsWith("mt4-btc:") && <p className="more-description">Dukascopy Bid · UTC 00:00 日界线</p>}
          {quote && <p className="more-description">Bid {formatPrice(quote.bid)} · Ask {formatPrice(quote.ask)} · {quote.observed_at ? displayTime(quote.observed_at, true) : "时间未知"}</p>}
        </>}
        {(action === "open" || action === "close") && <>
          {field("trade-lots", capture ? "手数上限" : "手数", lots, setLots)}
          {action === "close" && <p className="more-description">当前 {order?.lots && displayDecimal(order.lots,2)} 手。填入较小的手数可部分平仓。</p>}
        </>}
        {!capture && !manage && (action === "open" || action === "modify") && <>
          {field("trade-price", action === "open" && ["buy", "sell"].includes(type) ? "市价参考" : "订单价格", price, setPrice, action === "open")}
          <div className="trading-field-pair">{field("trade-sl", "止损", sl, setSl, action === "open")}
            {field("trade-tp", action === "open" ? "止盈（选填）" : "止盈", tp, setTp, false)}</div>
          {action === "modify" && <p className="more-description">留空保留原值。须保留止损，止盈填 0 可清除。</p>}
        </>}
        {market && <details className="trading-history" open={expanded} onToggle={e=>setExpanded(e.currentTarget.open)}>
          <summary>成交后管理（可选）</summary>
          {!rules.length&&!scale&&!recipe&&<PlanTemplates marketSide={type} accountId={account.id} disabled={locked} apply={(t,v,a)=>{setRecipe(t);setRules(v);setScale(a);dirty.current=true;stateChanged(true,false);}}/>}
          {recipe&&<p>{recipe.name} · v{recipe.version} · 价格、手数与额度需重新填写</p>}
          <PositionRules fixed rules={rules} disabled={locked} change={v=>{
            if(v.length!==rules.length||v.some((r,i)=>r.action!==rules[i].action||r.unit!==rules[i].unit))setRecipe(undefined);
            setRules(v);dirty.current=true;stateChanged(true,false);
          }}/>
          <ScaleInRules key={symbol+type+String(!!scale)} order={basis} disabled={locked} valueAtStart={scale} change={v=>{
            if(recipe?.body.steps[0]?.module==="entry" && (!v || !scale || v.unit!==scale.unit ||
              v.protection!==scale.protection || v.sizing!==scale.sizing || v.exitMode!==scale.exitMode ||
              !!v.closeR!==!!scale.closeR))setRecipe(undefined);
            setScale(v);dirty.current=true;stateChanged(true,false);}}/>
          {(!!rules.length||scale)&&field("watch-days","管理天数（从现在起）",days,setDays)}
        </details>}
        {(manage || capture) && <>

          <PositionRules fixed rules={rules} disabled={locked} change={v => { setRules(v); dirty.current = true; stateChanged(true, false); }} />
          {!!rules.length && field("watch-days", "管理天数（从现在起）", days, setDays)}
        </>}
        <Button type="submit" disabled={busy || !online || (manage && !rules.length) || (capture && !source)}>下一步：风险限制</Button>
      </FieldGroup> : <FieldGroup>
        <p className="more-description">{symbol}{capture ? ` · ${timeframe} 回撤做空 · 上限` : action === "open" && ` · ${orderTypes.find(t => t.value === type)?.label}`}{(action === "open" || action === "close") && ` · ${lots} 手`}</p>
        {account.identity.currency === "CHF" && symbol !== "BTCUSD" && <p className="more-description">风险上限以 USD 填写，按券商 USDCHF Bid 换算。汇率过期时暂停新增风险。</p>}
        <div className="trading-field-pair">{field("trade-loss", "单步风险上限 USD", loss, setLoss)}
          {field("trade-risk", "账户累计风险上限 USD", risk, setRisk)}</div>
        <div className="trading-field-pair">{field("trade-spread", "最大点差", spread, setSpread)}
          {field("trade-deviation", "最大成交偏离", deviation, setDeviation)}</div>
        <p className="more-description">点差和成交偏离均按品种的价格单位填写。</p>
        {!capture && !manage && field("trade-expiry", "有效分钟", minutes, setMinutes)}
        <div className="trading-form-actions">
          {action !== "cancel" && <Button type="button" variant="outline" disabled={locked} onClick={() => { setError(""); setStage("order"); }}>上一步</Button>}
          <Button type="submit" disabled={busy || !online}>{busy ? "正在预检…" : "保存并审阅"}</Button>
        </div>
        {request.current !== undefined && <Button type="button" variant="outline" disabled={busy} onClick={() => { request.current = undefined; keys.current.save = crypto.randomUUID(); redraw(n => n + 1); }}>重新填写意图</Button>}
      </FieldGroup>}
    </form> : <>
      {target && <p className="trading-review">参考入场 {target.entry} · 止损 {target.initial_sl} · {target.lots} 手</p>}
      <ManualReview review={impact} checked={checked} acknowledge={v=>setAccepted(v?impact?.impact_digest:undefined)}
        locked={busy||approvalDone.current} order={order} lots={action==="close"?lots:undefined}/>
      <PlanSummary spec={plan.spec} />
      <p className="more-description">{executable ? `确认后提交版本 ${plan.version}。受理后请查看券商结果。` : "草稿已保存，当前账户尚不能执行。可稍后从计划页审阅。"}</p>
      {!result && executable && <Button disabled={busy || !online || needsCheck} onClick={() => void perform(async () => {
        if(plan.spec.schema_version===2){
          const applied=await confirmInitial(account.id,plan,keys.current.approve,initialReviews.current,trading)
            .finally(()=>{submitAttempted.current=!!Object.keys(initialReviews.current).length;});
          const entry=applied.commands.find(c=>c.step_id==="entry");
          setResult("入场已受理 · "+(entry?.id??"请到计划页核对回执"));
          dirty.current=false;stateChanged(false,false);changed();return;
        }
        if (!approvalDone.current) {
          const preview = await trading.preview(account.id, plan.id);
          if (preview.issues.length) throw new Error(preview.steps?.find(s => s.error?.message)?.error?.message || preview.issues.join("、"));
          if(preview.impact_digest!==impact?.impact_digest){
            setAccepted(undefined);setImpact(preview);throw new Error("管理范围已改变，请重新核对后确认");
          }
          await trading.approve(account.id, plan, keys.current.approve,impact?.impact_digest);
          approvalDone.current = true;
        }
        if (capture || manage) {
          await trading.control(account.id, { ...plan, approved_version: plan.version }, "activate", keys.current.submit);
          setResult("计划已启用 · 可在计划页查看值守进度");
          dirty.current = false; stateChanged(false, false); changed(); return;
        }
        submitAttempted.current = true;
        const command = await trading.submit(account.id, plan, "manual", keys.current.submit);
        setResult(`${phases[command.state] || command.state} · ${command.id}`);
        dirty.current = false; stateChanged(false, false); changed();
      })}>{busy ? "提交中…" : capture || manage ? `批准并启用${accountMode(account)}值守` : submitAttempted.current ? "查询同一请求" : `确认提交到${accountMode(account)}账户`}</Button>}
    </>}
    {result && <p role="status">{result}</p>}
    {error && <p role="alert" className="mobile-inline-error">{error}</p>}
  </div>;
}
