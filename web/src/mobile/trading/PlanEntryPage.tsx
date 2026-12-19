import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ArrowLeft, ArrowDownToLine, LayoutTemplate } from "lucide-react";
import { errorMessage } from "../../api";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Field, FieldLabel } from "../components/ui/field";
import MobileSelect from "../MobileSelect";
import MobileSheet from "../MobileSheet";
import { MobileConfirm, useOverlayBack } from "../WatchOverlays";
import { displayTime } from "../displayTime";
import { decimalPlaces } from "./directOpenSizing";
import { price as formatPrice } from "./format";
import { PlanSummary } from "./TradingPlanSheet";
import { exitSteps, type Rule } from "./PositionRules";
import ScaleInRules, { addScale, type ScaleIn } from "./ScaleInRules";
import { bindRecipe, templateNeedsBinding } from "./recipeBinding";
import { EntryCheck, EntryGroup, EntryRow, EntrySectionHead } from "./EntryRows";
import { PlanModule, PlanRuleModule, scaleSummary, type PlanModuleName } from "./PlanModules";
import TradingDisclosure from "./TradingDisclosure";
import type { ManagementPlanDraft } from "./HoldingHandoff";
import { trading, type Account, type Plan, type Recipe, type Spec, type SplitBudget, type Step } from "./trading";

type EntryMode = "pending" | "capture" | "split_market";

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
const holdingSides = [{ value: "buy", label: "多仓" }, { value: "sell", label: "空仓" }];

function managementTitle(symbol: string, side: "buy" | "sell", rules: Rule[]) {
  return `${symbol} · ${side === "buy" ? "多" : "空"}头${rules.some(r => ["all","part","fixed"].includes(r.action)) ? "退出" : "保护"}`;
}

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

export default function PlanEntryPage({ account, identity, templateStart, initialDraft, online, changed, close, openSaved, renderManagement }: {
  account: Account; identity: ReactNode; templateStart: boolean;
  initialDraft?: Plan;
  online: boolean; changed(): void; close(): void; openSaved(plan: Plan): void;
  renderManagement(draft: ManagementPlanDraft, stateChanged: (dirty: boolean, busy: boolean) => void): ReactNode;
}) {
  const instruments = (account.snapshot.instruments || []).filter(i => symbols.includes(i.symbol));
  const draftRules = initialDraft?.spec.management_rules;
  const page = useRef<HTMLElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const formId = useId(), headingId = useId();
  const [choosingTemplate, setChoosingTemplate] = useState(templateStart);
  const [editing, setEditing] = useState(!templateStart);
  const [discard, setDiscard] = useState(false);
  const [templates, setTemplates] = useState<Recipe[]>();
  const [templateMessage, setTemplateMessage] = useState("");
  const [templateBusy, setTemplateBusy] = useState(false);
  const [pickedTemplate, setPickedTemplate] = useState("");
  const [recipe, setRecipe] = useState<Recipe>();
  const [entryEnabled, setEntryEnabled] = useState(false);
  const [openModule, setOpenModule] = useState<PlanModuleName>();
  const [title, setTitle] = useState(() => draftRules && initialDraft?.spec.title !== managementTitle(draftRules.symbol, draftRules.side, draftRules.rules)
    ? initialDraft?.spec.title ?? "" : "");
  const [management, setManagement] = useState(false);
  const [managementDirty, setManagementDirty] = useState(false);
  const [managementBusy, setManagementBusy] = useState(false);
  const [managementHours, setManagementHours] = useState(draftRules ? String(draftRules.hours) : undefined);
  const [symbol, setSymbol] = useState(draftRules?.symbol ?? (instruments.length === 1 ? instruments[0].symbol : ""));
  const [mode, setMode] = useState<EntryMode>("pending");
  const [side, setSide] = useState<"buy" | "sell" | "">(draftRules?.side ?? "");
  const [target, setTarget] = useState("");
  const [pendingKind, setPendingKind] = useState("auto");
  const [sl, setSl] = useState("");
  const [tp, setTp] = useState("");
  const [tpLots, setTpLots] = useState("");
  const [splitBudget, setSplitBudget] = useState<SplitBudget>();
  const [lots, setLots] = useState("");
  const [hours, setHours] = useState("24");
  const [days, setDays] = useState("7");
  const [timeframe, setTimeframe] = useState("H4");
  const [chase, setChase] = useState("");
  const [loss, setLoss] = useState("10");
  const [risk, setRisk] = useState("50");
  const [spread, setSpread] = useState(defaults[symbol]?.spread || "");
  const [deviation, setDeviation] = useState(defaults[symbol]?.deviation || "");
  const [rules, setRules] = useState<Rule[]>(draftRules?.rules ?? []);
  const [scale, setScale] = useState<ScaleIn>();
  const [stage, setStage] = useState<"form" | "review">("form");
  const [plan, setPlan] = useState(initialDraft);
  const [result, setResult] = useState("");
  const [draftSaved, setDraftSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const keys = useRef({ save: crypto.randomUUID(), approve: crypto.randomUUID(), submit: crypto.randomUUID(),
    version: -1, request: undefined as { account_id: string; plan_id?: string; expected_version: number; idempotency_key: string; spec: Spec } | undefined });
  const editVersion = useRef(0);
  const savedEdit = useRef(-1);
  const [dirty, setDirty] = useState(false);
  const quote = account.snapshot.quotes?.[symbol];
  const instrument = instruments.find(i => i.symbol === symbol);
  const captureSource = account.capture_sources?.[symbol];
  const capture = mode === "capture";
  const splitMarket = mode === "split_market";
  const hasRecentQuote = !!quote && Date.now() >= quote.observed_at && Date.now() - quote.observed_at <= 15_000;
  const derived = !side ? "" : splitMarket ? side : pendingKind === "auto" ? pendingType(side, target, hasRecentQuote ? quote : undefined)
    : `${side}_${pendingKind}`;
  const phrase = pendingPhrase(derived, target);
  const selectedTemplate = templates?.find(item => item.template_id === pickedTemplate);
  const pageTitle = choosingTemplate ? (editing ? "套用模板" : "从模板创建")
    : stage === "review" ? "审阅计划" : draftRules ? "编辑计划" : "新建计划";

  useEffect(() => {
    if (scroll.current) scroll.current.scrollTop = 0;
    heading.current?.focus({ preventScroll: true });
  }, [pageTitle]);

  function back() {
    if (busy) return;
    if (choosingTemplate && editing) setChoosingTemplate(false);
    else if (stage === "review" && !plan?.approved_version) setStage("form");
    else if (dirty) setDiscard(true);
    else close();
  }
  useOverlayBack(page, back);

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
    setDraftSaved(false);
    setError("");
    setDirty(true);
  }

  function edit<T>(setter: (value: T) => void, value: T) {
    setter(value);
    touch();
  }

  function editEntry<T>(setter: (value: T) => void, value: T) {
    setEntryEnabled(true);
    edit(setter, value);
  }

  function selectSymbol(value: string) {
    edit(setSymbol, value);
    setSpread(defaults[value]?.spread || "");
    setDeviation(defaults[value]?.deviation || "");
    if (!symbol) return;
    setTarget("");
    setSl("");
    setTp("");
    setTpLots("");
    setLots("");
    setRules(rules.map(rule => ({ ...rule, value: rule.unit === "r" ? rule.value : "",
      ...(rule.action === "stop" ? { stop: "" } : {}) })));
    if (scale) setScale({ ...scale, stop: "", threshold: scale.unit === "r" ? scale.threshold : "" });
  }

  function selectSide(value: string) {
    if (value !== "buy" && value !== "sell") return;
    edit(setSide, value);
    if (!side) return;
    setSl("");
    setTp("");
    if (recipe && templateSide(recipe) && templateSide(recipe) !== value) {
      setRecipe(undefined);
      setRules([]);
      setScale(undefined);
    } else if (scale) {
      setScale({ ...scale, stop: "" });
    }
  }

  function editRules(value: Rule[]) {
    if (recipe && (value.length !== rules.length || value.some((rule, index) =>
      rule.unit !== rules[index].unit || rule.action !== rules[index].action))) setRecipe(undefined);
    edit(setRules, value);
  }

  function editScale(value?: ScaleIn) {
    if (recipe && (!value || !scale || value.unit !== scale.unit || value.sizing !== scale.sizing ||
      value.protection !== scale.protection || value.exitMode !== scale.exitMode || !!value.closeR !== !!scale.closeR))
      setRecipe(undefined);
    edit(setScale, value);
  }

  const moduleToggle = (name: PlanModuleName) => (open: boolean) => setOpenModule(open ? name : undefined);

  function chooseTemplate(item: Recipe) {
    if (templateNeedsBinding(item)) {
      setTemplateMessage("该模板需要绑定已有持仓，请从订单或计划页套用");
      return;
    }
    const nextSide = templateSide(item) || side;
    const bound = bindRecipe(item, nextSide || undefined);
    if (typeof bound === "string") {
      setTemplateMessage(bound);
      return;
    }
    setTpLots("");
    setTemplateMessage("");
    setSide(nextSide);
    setRecipe(item);
    setEntryEnabled(true);
    setMode("pending");
    setRules(bound.rules);
    setScale(bound.scale);
    setEditing(true);
    setChoosingTemplate(false);
    touch();
  }

  async function saveDraft(): Promise<Plan> {
    if (plan && savedEdit.current === editVersion.current) return plan;
    if (!symbol || !side) throw new Error("请选择品种和持仓方向");
    if (!entryEnabled) {
      const duration = Number(managementHours ?? Number(days) * 24);
      exitSteps(rules, {symbol, rule_version: "", max_spread: "", max_deviation: "", max_loss_usd: ""}, "");
      return persist({
        ...initialDraft?.spec,
        schema_version: 2, title: title.trim() || managementTitle(symbol, side, rules),
        expires_at: Date.now() + duration * 3600000, max_account_risk_usd: initialDraft?.spec.max_account_risk_usd ?? "10", steps: [],
        management_rules: {
          symbol, side, hours: duration,
          rules: rules.map(({unit,value,action,percent,stop,tp,lots,managed_kind,managed_exit}) => ({unit,value:value || undefined,action,percent,
            managed_kind,managed_exit,
            ...(action === "stop" ? {stop} : {}), ...(action === "broker_tp" ? {tp} : {}), ...(action === "fixed" ? {lots} : {})})),
        },
      });
    }
    if (!instrument) throw new Error("缺少券商合约规则");
    setError("");
    if (!(Number(lots) > 0)) throw new Error(capture ? "请填写手数上限" : "请填写手数");
    if (capture) {
      if (!captureSource) throw new Error("此品种没有唯一可用的自建行情源");
      if (!(Number(chase) > 0)) throw new Error("请填写最大追入距离（ATR 倍数）");
    } else {
      if (!splitMarket && !(Number(target) > 0)) throw new Error("请填写挂单目标价");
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
      if (rules.some(rule => rule.managed_kind || ["broker_tp", "clear_tp"].includes(rule.action)))
        throw new Error("回撤捕捉目前支持盘中价格和 R 规则。请调整规则，或在成交后给持仓设置这条规则。");
      const exits = exitSteps(rules, { symbol, rule_version: instrument.version, max_spread: spread,
        max_deviation: deviation, max_loss_usd: loss }, "entry");
      spec = {
        title: title.trim() || `${symbol} · ${timeframe} 回撤做空`,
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
      if (until <= deadline) throw new Error("管理天数须覆盖入场有效期");
      const entryPrice = splitMarket ? (hasRecentQuote ? quote?.[side === "buy" ? "ask" : "bid"] : undefined) : target;
      if (!entryPrice) throw new Error("等待券商最新市价，收到后可保存参考价");
      const split = splitMarket || !!tpLots.trim();
      if (split && recipe) throw new Error("请先清除模板，再设置拆票入场");
      const openingAlias = split ? "entry-remainder" : "entry";
      const intent = { action: "open" as const, symbol, rule_version: instrument.version, order_type: derived,
        lots, price: entryPrice, sl, max_spread: spread, max_deviation: deviation, max_loss_usd: loss };
      const opening: Step[] = [{ id: "entry", module: "entry", intent: {...intent, ...(tp ? {tp} : {})} }];
      if (split) {
        if (!(Number(tp) > 0)) throw new Error("请填写第一张票的券商止盈价");
        const lotStep = Number(instrument.lot_step);
        const total = Number(lots) / lotStep, first = Number(tpLots) / lotStep;
        if (!(Number(tpLots) >= Number(instrument.lot_min)) || !(first < total)
          || Math.abs(total - Math.round(total)) > 1e-6 || Math.abs(first - Math.round(first)) > 1e-6) {
          throw new Error("止盈手数须小于总手数，两者都要符合券商步长");
        }
        const remainder = ((Math.round(total) - Math.round(first)) * lotStep).toFixed(decimalPlaces(instrument.lot_step));
        if (Number(remainder) < Number(instrument.lot_min)) throw new Error("余量小于券商最小手数");
        opening[0].intent.lots = tpLots;
        opening.push({id: openingAlias, module: "entry", intent: {...intent, lots: remainder}});
      }
      const exits = exitSteps(rules, { symbol, rule_version: instrument.version, max_spread: spread,
        max_deviation: deviation, max_loss_usd: loss }, openingAlias);
      spec = {
        schema_version: 2,
        ...(split ? {split_entry: "broker_tp_v1" as const} : {}),
        title: title.trim() || (recipe ? `${symbol} · ${recipe.name}` : `${symbol} · ${side === "buy" ? "买入" : "卖出"}${splitMarket ? "市价拆票" : split ? "拆票挂单" : "挂单"}`),
        entry_deadline: deadline, expires_at: until, max_account_risk_usd: risk, notify_ntfy: true,
        steps: opening,
      };
      for (const row of exits) spec.steps.push({ ...row, module: row.intent.action === "modify" ? "protection" : "exit" });
      if (scale) addScale(spec, openingAlias, { symbol, order_type: side, open_price: entryPrice, position: { initial_sl: sl } },
        scale, instrument.version, spread, deviation, loss);
      if (recipe) {
        const bound = recipe.body.steps[0]?.module === "entry" ? spec.steps : exits;
        spec.template_source = { template_id: recipe.template_id, version: recipe.version, instances: [bound.map(s => s.id)] };
      }
    }
    return persist(spec);
  }

  async function persist(spec: Spec) {
    if (keys.current.version !== editVersion.current || !keys.current.request) {
      keys.current.version = editVersion.current;
      keys.current.save = crypto.randomUUID();
      keys.current.approve = crypto.randomUUID();
      keys.current.submit = crypto.randomUUID();
      keys.current.request = { account_id: account.id, plan_id: plan?.id, expected_version: plan?.version ?? 0,
        idempotency_key: keys.current.save, spec };
    }
    const saved = await trading.save(keys.current.request);
    setPlan(saved);
    savedEdit.current = keys.current.version;
    setDirty(false);
    changed();
    return saved;
  }

  async function saveForReview() {
    const saved = await saveDraft();
    const preview = await trading.previewEntry(account.id, saved.id);
    if (preview.version !== saved.version || preview.digest !== saved.digest) {
      throw new Error("计划已更新，请从计划页重新审阅");
    }
    if (preview.issues.length) {
      throw new Error(preview.steps?.find(s => s.error?.message)?.error?.message || preview.issues.join("、"));
    }
    setSplitBudget(preview.split_budget);
    setStage("review");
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
    setError("");
    try { await fn(); } catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  }

  function field(id: string, label: string, value: string, setter: (value: string) => void, required = true) {
    return <Field><FieldLabel htmlFor={id}>{label}</FieldLabel><Input id={id} inputMode="decimal" autoComplete="off"
      pattern="[0-9]{1,18}(\.[0-9]{1,10})?" title="请输入十进制数，最多 10 位小数" required={required}
      value={value} disabled={busy} onChange={e => editEntry(setter, e.target.value)} /></Field>;
  }

  function layout(content: ReactNode, actions?: ReactNode) {
    return <section ref={page} className="trading-full-page plan-entry-page mobile-controls"
      aria-labelledby={headingId} data-mobile-overlay="true" data-mobile-dirty={dirty || busy || undefined}>
      <header className="trading-full-header">
        <HeaderIconButton icon={ArrowLeft} label={stage === "review" && !plan?.approved_version ? "返回修改"
          : choosingTemplate && editing ? "返回新建计划" : draftRules ? "返回计划详情" : "返回计划列表"} disabled={busy} onClick={back} />
        <div className="plan-entry-heading">
          <h1 id={headingId} ref={heading} tabIndex={-1}>{pageTitle}</h1>
          {!choosingTemplate && identity}
        </div>
      </header>
      <div className="trading-full-scroll plan-entry-scroll" ref={scroll}>{content}</div>
      {actions && <footer className="plan-entry-actions">{actions}</footer>}
      {discard && <MobileConfirm title="放弃本次修改？" description="本次更改尚未保存，放弃后将丢失。"
        actionLabel="放弃修改" cancelLabel="继续编辑" destructive onClose={() => setDiscard(false)} onAccept={close} />}
      <MobileSheet title="选择持仓" className="trading-sheet" open={management}
        dirty={managementDirty} dismissible={!managementBusy} close={() => setManagement(false)}
        onClosed={() => { setManagementDirty(false); setManagementBusy(false); }}>
        {management && renderManagement({
          title, rules, scale, hours: managementHours ?? String(Number(days) * 24), module: openModule, plan, symbol, side,
          back: draft => {
            setTitle(draft.title);
            setRules(draft.rules);
            setScale(draft.scale);
            setManagementHours(draft.hours);
            setManagement(false);
            touch();
          },
        }, (nextDirty, nextBusy) => { setManagementDirty(nextDirty); setManagementBusy(nextBusy); })}
      </MobileSheet>
    </section>;
  }

  if (choosingTemplate) {
    return layout(<div className="mobile-trading">
      {!editing && <p className="more-description">只复制规则，不复制订单和执行记录</p>}
      {templateMessage && <p role="alert" className="mobile-inline-error">{templateMessage}</p>}
      <section className="trading-entry-section">
        <EntrySectionHead title="我的模板" action={
          <Button type="button" variant="plain" disabled={templateBusy} onClick={() => {
            setTemplateMessage("");
            setEditing(true);
            setChoosingTemplate(false);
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
    </div>, <Button type="button" disabled={templateBusy || !selectedTemplate || templateNeedsBinding(selectedTemplate)}
      onClick={() => { if (selectedTemplate) chooseTemplate(selectedTemplate); }}>使用模板</Button>);
  }

  if (stage === "review" && plan) {
    return layout(<div className="mobile-trading">
      <PlanSummary spec={plan.spec} />
      {splitBudget?.status === "estimated" && <dl className="mobile-facts" aria-label="拆票风险核算">
        <div><dt>两笔初始风险</dt><dd>{formatPrice(splitBudget.initial_risk_usd)} USD</dd></div>
        <div><dt>含现有敞口的账户风险</dt><dd>{formatPrice(splitBudget.account_risk_usd)} USD</dd></div>
        <div><dt>预计保证金</dt><dd>{formatPrice(splitBudget.margin)} {splitBudget.currency}</dd></div>
      </dl>}
      {splitBudget?.status === "awaiting_snapshot" && <p className="more-description">等待最新券商快照，发送首张票前核算两笔合计风险和保证金。</p>}
      {!result && <p className="more-description">
        {plan.approved_version ? "已批准。启动值守后，OMS 会按批准的规则等待执行条件。"
          : "批准后锁定本版规则。可稍后在计划页启动值守。"}
      </p>}
      {result && <p role="status">{result}</p>}
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    </div>, result ? undefined : plan.approved_version
      ? <Button disabled={busy || !online} onClick={() => void perform(enable)}>启动值守</Button>
      : <Button disabled={busy || !online} onClick={() => void perform(approve)}>批准计划</Button>);
  }

  const hasRules = entryEnabled || rules.length > 0 || !!scale;
  const scopeReady = !!symbol && !!side;
  const entrySummary = entryEnabled ? [
    capture ? `${timeframe} 回撤做空` : splitMarket ? "市价拆票" : phrase || "挂单入场",
    lots && `${lots} 手`,
  ].filter(Boolean).join(" · ") : undefined;
  function submit(review: boolean) {
    if (!hasRules || !online || busy || (!scopeReady && (entryEnabled || !scale))) return;
    if (!entryEnabled) {
      if (scale) {
        setManagement(true);
        return;
      }
      void perform(async () => { openSaved(await saveDraft()); });
      return;
    }
    void perform(review ? saveForReview : async () => { await saveDraft(); setDraftSaved(true); });
  }

  return layout(<div className="mobile-trading">
    <form id={formId} className="trading-form plan-editor" noValidate onSubmit={e => { e.preventDefault(); submit(true); }}>
      <div className="plan-editor-top">
        <strong>计划范围</strong>
        {!draftRules && <Button type="button" variant="plain" className="plan-template-action" disabled={busy} onClick={() => setChoosingTemplate(true)}>
          <LayoutTemplate size={16} aria-hidden="true" />套用模板
        </Button>}
      </div>
      <div className="plan-editor-scope trading-field-pair">
        <Field><FieldLabel htmlFor="plan-symbol">品种</FieldLabel><MobileSelect id="plan-symbol" label="品种" placeholder="选择品种"
          disabled={busy} value={symbol} onChange={selectSymbol} items={symbols.map(value => ({ value, label: value }))} /></Field>
        <Field><FieldLabel htmlFor="plan-side">持仓方向</FieldLabel><MobileSelect id="plan-side" label="持仓方向" placeholder="选择方向"
          disabled={busy || (entryEnabled && capture)} value={side} onChange={selectSide} items={holdingSides} /></Field>
      </div>
      {(draftRules || (!entryEnabled && rules.length > 0 && !scale)) && <Field className="plan-editor-name">
        <FieldLabel htmlFor="management-title">计划名称</FieldLabel><Input id="management-title" maxLength={120}
          disabled={busy} value={title} onChange={e => edit(setTitle, e.target.value)} placeholder="选填" />
      </Field>}
      {recipe && <p className="trading-review">已套用模板：<strong>{recipe.name}</strong> · v{recipe.version}
        <Button type="button" variant="plain" disabled={busy}
          onClick={() => { setRecipe(undefined); setRules([]); setScale(undefined); touch(); }}>清除模板</Button></p>}
      <div className="plan-editor-modules">
        <PlanModule name="entry" summary={entrySummary} open={openModule === "entry"} onToggle={moduleToggle("entry")} disabled={busy || !!draftRules}>
          <Field><FieldLabel htmlFor="plan-title">计划名称</FieldLabel><Input id="plan-title" maxLength={120} disabled={busy}
            value={title} placeholder="选填" onChange={e => edit(setTitle, e.target.value)} /></Field>
          <Field><FieldLabel htmlFor="plan-mode">入场方式</FieldLabel><MobileSelect id="plan-mode" disabled={busy || !!recipe}
              label="入场方式" value={mode} onChange={v => {
                if (v === "capture" && scale) {
                  setError("请先移除加仓规则，再改为回撤捕捉");
                  return;
                }
                editEntry(setMode, v as EntryMode);
                if (v === "capture") setSide("sell");
                if (v === "split_market") setHours("1");
                setStage("form");
              }} items={[{ value: "pending", label: "挂单入场" }, { value: "split_market", label: "市价拆票" },
                { value: "capture", label: "条件值守 · 回撤做空" }]} /></Field>
          {capture ? <>
            <div className="trading-field-pair">
              <Field><FieldLabel htmlFor="plan-timeframe">周期</FieldLabel><MobileSelect id="plan-timeframe" disabled={busy}
                label="回撤周期" value={timeframe} onChange={v => editEntry(setTimeframe, v)}
                items={[...(account.identity.environment === "demo" ? ["M1"] : []), "H4", "D1"].map(v => ({ value: v, label: v }))} /></Field>
              {field("plan-chase", "最大追入距离（ATR 倍数）", chase, setChase)}
            </div>
            {field("plan-lots", "手数上限", lots, setLots)}
          </> : <>
            {!splitMarket && <>{field("plan-target", "挂单目标价", target, setTarget)}
            <Field><FieldLabel htmlFor="plan-pending-kind">挂单方式</FieldLabel>
              <MobileSelect id="plan-pending-kind" label="挂单方式" disabled={busy || !side} value={pendingKind}
                onChange={v => editEntry(setPendingKind, v)} items={[
                  { value: "auto", label: "按报价判断" },
                  ...(side ? [{ value: "limit", label: pendingSide[`${side}_limit`] },
                    { value: "stop", label: pendingSide[`${side}_stop`] }] : []),
                ]} />
            </Field></>}
            <div className="trading-field-pair">
              {field("plan-sl", "初始止损（必填）", sl, setSl)}
              {field("plan-tp", splitMarket ? "券商止盈价" : "止盈（选填）", tp, setTp, splitMarket)}
            </div>
            <div className="trading-field-pair">
              {field("plan-lots", "手数", lots, setLots)}
              {(splitMarket || tp && !recipe) && field("plan-tp-lots", splitMarket ? "止盈手数" : "止盈手数（选填）", tpLots, setTpLots, splitMarket)}
            </div>
            {(splitMarket || tp && tpLots) && <p className="more-description">拆成两张票。第一张由券商止盈，余量使用计划里的保护、加仓和平仓规则。</p>}
          </>}
          <div className="plan-entry-callout" aria-live="polite">
            <strong>{capture ? `条件值守 · ${timeframe} 前低下方自动挂空` : splitMarket ? "市价参考" : "挂单方式"}</strong>
            {capture ? <p>前一根收盘低点下方挂空，高点上方止损，两侧各留 0.3 × ATR14。
              {timeframe === "M1" && " M1 仅用于模拟账户快速验收。"} {!captureSource && " 此品种没有唯一可用的自建行情源。"}</p>
              : splitMarket ? <p>保存草稿时锁定参考价，两张票均须满足批准的成交偏差。</p>
              : <p>{phrase || (hasRecentQuote ? "填写方向与目标价，或手动选择挂单方式。" : "暂无最新报价，请手动选择挂单方式。")}</p>}
            {hasRecentQuote && quote && <small>Bid {formatPrice(quote.bid)} · Ask {formatPrice(quote.ask)} · {quote.observed_at ? displayTime(quote.observed_at, true) : "时间未知"}</small>}
          </div>
          <div className="trading-field-pair">
            <Field><FieldLabel htmlFor="plan-hours">{splitMarket ? "入场有效（小时）" : "挂单有效（小时）"}</FieldLabel><MobileSelect id="plan-hours" disabled={busy} label={splitMarket ? "入场有效小时" : "挂单有效小时"}
              value={hours} onChange={v => editEntry(setHours, v)} items={hoursOptions.map(v => ({ value: v, label: v + " 小时" }))} /></Field>
            <Field><FieldLabel htmlFor="plan-days">成交后管理天数</FieldLabel><MobileSelect id="plan-days" disabled={busy} label="成交后管理天数"
              value={days} onChange={v => edit(setDays, v)} items={dayOptions.map(v => ({ value: v, label: v + " 天" }))} /></Field>
          </div>
          <TradingDisclosure title="风险限制" meta={`${loss || "—"} USD`}>
            {account.identity.currency === "CHF" && symbol !== "BTCUSD" && <p className="more-description">风险上限以 USD 填写，按券商 USDCHF Bid 换算。</p>}
            <div className="trading-field-pair">
              {field("plan-loss", "单步风险上限 USD", loss, setLoss)}
              {field("plan-risk", "账户累计风险上限 USD", risk, setRisk)}
            </div>
            <div className="trading-field-pair">
              {field("plan-spread", "最大点差", spread, setSpread)}
              {field("plan-deviation", "最大成交偏离", deviation, setDeviation)}
            </div>
          </TradingDisclosure>
          {entryEnabled && <Button type="button" variant="plain" disabled={busy} onClick={() => {
            setEntryEnabled(false);
            setRecipe(undefined);
            setOpenModule(undefined);
            touch();
          }}>移除入场</Button>}
        </PlanModule>
        <PlanRuleModule name="protection" rules={rules} change={editRules}
          context={{symbol,side,source:account.exit_sources?.[symbol],currency:account.identity.currency,legacyCapture:entryEnabled && capture}}
          open={openModule === "protection"} onToggle={moduleToggle("protection")} disabled={busy} />
        <PlanModule name="add" summary={scaleSummary(scale)} open={openModule === "add"} onToggle={moduleToggle("add")} disabled={busy || !!draftRules}>
          {!entryEnabled ? <Button type="button" variant="outline" disabled={!online || busy} onClick={() => setManagement(true)}>
            选择原仓并设置加仓
          </Button> : capture ? <p className="more-description">回撤捕捉成交后，可为持仓另设加仓规则。</p> : !side ?
            <p className="more-description">请先选择持仓方向。</p> :
            <ScaleInRules key={symbol + side + String(!!scale)} order={{ symbol, order_type: side, open_price: splitMarket && quote ? quote[side === "buy" ? "ask" : "bid"] : target, position: { initial_sl: sl } }}
              disabled={busy} valueAtStart={scale} change={editScale} />}
        </PlanModule>
        <PlanRuleModule name="exit" rules={rules} change={editRules}
          context={{symbol,side,source:account.exit_sources?.[symbol],currency:account.identity.currency,legacyCapture:entryEnabled && capture}}
          open={openModule === "exit"} onToggle={moduleToggle("exit")} disabled={busy} />
      </div>
      {draftSaved && <p role="status" className="more-description">草稿已保存</p>}
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    </form>
  </div>, !entryEnabled && rules.length > 0 && !scale
    ? <Button type="submit" form={formId} disabled={busy || !online || !scopeReady}>{busy ? "保存中…" : "保存计划"}</Button>
    : <>
    <Button type="button" variant="outline" disabled={busy || !online || !hasRules || !scopeReady || draftSaved} onClick={() => submit(false)}>保存草稿</Button>
    <Button type="submit" form={formId} disabled={busy || !online || !hasRules || !scopeReady}>{busy ? "处理中…" : "审阅计划"}</Button>
  </>);
}
