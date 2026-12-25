import { ReviewNotice } from "./ReviewNotice";
import ExitQueueReview, { type ExitQueue } from "./ExitQueueReview";
import { rebindRules, rebindScale } from "./recipeBinding";
import { entryEstimate, useEntryRemaining } from "./entryReview";
import { restoreEntry } from "./entryDraft";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ArrowLeft, LayoutTemplate } from "lucide-react";
import { errorMessage } from "../../api";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Field, FieldLabel } from "../components/ui/field";
import MobileSelect from "../MobileSelect";
import MobileSheet from "../MobileSheet";
import { MobileConfirm, useOverlayBack } from "../WatchOverlays";
import { displayTime } from "../displayTime";
import { price as formatPrice } from "./format";
import { PlanSummary } from "./TradingPlanSheet";
import { exitSettings, exitSteps, type Rule } from "./PositionRules";
import {bindScope,ScaleReview} from "./ScalePolicyEditor";
import ScaleInRules, { pendingScale, addScale, type ScaleIn } from "./ScaleInRules";
import { bindRecipe, templateNeedsBinding } from "./recipeBinding";
import { TemplateList, TemplateEditor } from "./TemplateLibrary";
import { PlanModule, PlanRuleModule, scaleSummary, type PlanModuleName } from "./PlanModules";
import TradingDisclosure from "./TradingDisclosure";
import type { ManagementPlanDraft } from "./HoldingHandoff";
import { trading, type Account, type Plan, type Recipe, type Spec, type Step } from "./trading";

import ExitLinePicker from "./ExitLinePicker";
import type {ExitLinePoint} from "./trading";
type EntryMode = "pending" | "capture" | "trend" | "sma20_v1";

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

export default function PlanEntryPage({ session, account, identity, templateStart, initialDraft, online, changed, close, openSaved, renderManagement }: {
  account: Account; identity: ReactNode; templateStart: boolean;
  initialDraft?: Plan;
  session: import("./trading").TradingSession;
  online: boolean; changed(): void; close(): void; openSaved(plan: Plan): void;
  renderManagement(draft: ManagementPlanDraft, stateChanged: (dirty: boolean, busy: boolean) => void): ReactNode;
}) {
  const instruments = (account.snapshot.instruments || []).filter(i => symbols.includes(i.symbol));
  const restored = restoreEntry(initialDraft);
  const original = restored?.intent??initialDraft?.spec.pending_scale?.intent, signal = restored?.signal, captureRule = restored?.capture;
  const draftRules = initialDraft?.spec.management_rules;
  const [activation,setActivation]=useState<import("./trading").Activation>();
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
  const [library,setLibrary]=useState<"choose"|"manage"|"edit">("choose");
  const [editTemplate,setEditTemplate]=useState<Recipe>();
  const [retryTemplates,retry]=useState(0);
  const [pickedTemplate, setPickedTemplate] = useState("");
  const [recipe, setRecipe] = useState<Recipe>();
  const [entryEnabled, setEntryEnabled] = useState(!!restored);
  const [openModule, setOpenModule] = useState<PlanModuleName | undefined>(restored?"entry":undefined);
  const [title, setTitle] = useState(() => restored ? restored.spec.title : draftRules && initialDraft?.spec.title !== managementTitle(draftRules.symbol, draftRules.side, draftRules.rules)
    ? initialDraft?.spec.title ?? "" : "");
  const [management, setManagement] = useState(false);
  const [managementDirty, setManagementDirty] = useState(false);
  const [managementBusy, setManagementBusy] = useState(false);
  const [managementHours, setManagementHours] = useState(draftRules ? String(draftRules.hours) : undefined);
  const [symbol, setSymbol] = useState(original?.symbol ?? draftRules?.symbol ?? (instruments.length === 1 ? instruments[0].symbol : ""));
  const [mode, setMode] = useState<EntryMode>(captureRule?"capture":signal?.basis==="trend" || signal?.basis==="sma20_v1"?signal.basis:"pending");
  const [side, setSide] = useState<"buy" | "sell" | "">(original ? original.order_type?.startsWith("buy")?"buy":"sell" : draftRules?.side ?? "");
  const [points,setPoints]=useState<ExitLinePoint[]>(signal?.points ?? []);
  const [picking,setPicking]=useState(false);
  const [target, setTarget] = useState((signal?.base ?? original?.price) ?? (""));
  const [protectFill, setProtectFill] = useState((captureRule?.protect_fill) ?? (false));
  const [onClose, setOnClose] = useState((restored ? captureRule?.trigger==="close" || (!!signal && !original?.order_type?.endsWith("_stop")) : undefined) ?? (false));
  const [offset, setOffset] = useState(!!signal?.multiplier);
  const [multiplier, setMultiplier] = useState((signal?.multiplier) ?? ("0.3"));
  const [compare, setCompare] = useState((signal?.direction) ?? (""));
  const [queue,setQueue] = useState<ExitQueue>();
  const [estimate, setEstimate] = useState("");
  const [pendingKind, setPendingKind] = useState((original?.order_type?.split("_")[1]) ?? ("auto"));
  const [sl, setSl] = useState((original?.sl) ?? (""));
  const [tp, setTp] = useState((original?.tp) ?? (""));
  const [lots, setLots] = useState((original?.lots) ?? ("0.1"));
  const [budget, setBudget] = useState((original ? original.sizing==="risk_budget_usd_v1" : undefined) ?? (true));
  const deadlines = useRef<{entry?: number; management?: number}>({entry:restored?.spec.entry_deadline ?? undefined, management:restored?.spec.expires_at??undefined});
  const [hours, setHours] = useState(restored?"saved":"24");
  const [days, setDays] = useState(restored?.spec.management_end==="until_flat"?"until_flat":restored?"saved":"7");
  const [timeframe, setTimeframe] = useState((captureRule?.timeframe ?? signal?.timeframe) ?? ("H4"));
  const [chase, setChase] = useState((signal?.max_chase_atr ?? captureRule?.max_chase_atr) ?? ("0.3"));
  const [loss, setLoss] = useState((original?.max_loss_usd) ?? ("10"));
  const [risk, setRisk] = useState((initialDraft?.spec.max_account_risk_usd) ?? ("50"));
  const [spread, setSpread] = useState((original?.max_spread) ?? (defaults[symbol]?.spread || ""));
  const [deviation, setDeviation] = useState((original?.max_deviation) ?? (defaults[symbol]?.deviation || ""));
  const [rules, setRules] = useState<Rule[]>(restored?.rules ?? draftRules?.rules ?? []);
  const [scale, setScale] = useState<ScaleIn | undefined>(restored?.scale??pendingScale(initialDraft?.spec));
  const [stage, setStage] = useState<"form" | "review">("form");
  const [plan, setPlan] = useState(initialDraft);
  const remaining = useEntryRemaining(stage==="review" && plan ? plan.spec.entry_deadline : undefined);
  const expired = !!plan?.spec.entry_deadline && plan.spec.entry_deadline <= Date.now();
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
  const captureSource = account.capture_sources?.[symbol] ?? account.exit_sources?.[symbol];
  const capture = mode === "capture";
  const curve = mode === "trend" || mode === "sma20_v1";
  const hasRecentQuote = !!quote && Date.now() >= quote.observed_at && Date.now() - quote.observed_at <= 15_000;
  const smaFrames=account.entry_indicators?.[symbol] ?? [];
  const signalSource = account.exit_sources?.[symbol] ?? captureSource;
  const anchorKeyFor = (frame:string) => JSON.stringify([symbol,side,frame,mode,signalSource?.revision_id]);
  const anchorKey = anchorKeyFor(timeframe);
  const entryFrames = [...(account.identity.environment==="demo"?["M1"]:[]),"H1","H4","D1"];
  const previousAnchorKey = useRef(anchorKey);
  useEffect(()=>{
    if (previousAnchorKey.current !== anchorKey) {
      previousAnchorKey.current = anchorKey;
      setPoints([]);setPicking(false);
    }
  },[anchorKey]);
  const direction = compare || (side === "buy" ? "above" : "below");
  const derived = !side ? "" : onClose ? side : offset ? side + "_stop" : pendingKind === "auto" ? pendingType(side, target, hasRecentQuote ? quote : undefined)
    : `${side}_${pendingKind}`;
  const phrase = curve ? `${timeframe} 收盘${direction==="above"?"上穿":"下穿"}${mode==="trend"?"趋势线":"SMA20"}后市价${side==="buy"?"买入":"卖出"}` : onClose ? `${timeframe} 收盘${direction === "above" ? "高于" : "低于"}门槛后市价${side === "buy" ? "买入" : "卖出"}`
    : offset ? "在基准价向突破方向偏移 ATR 后挂单" : pendingPhrase(derived, target);
  const selectedTemplate = templates?.find(item => item.template_id === pickedTemplate);
  const pageTitle = library==="edit" ? (editTemplate?"编辑模板":"新建模板") : library==="manage" ? "管理模板" : choosingTemplate ? (editing ? "套用模板" : "从模板创建")
    : stage === "review" ? "审阅计划" : initialDraft ? "编辑计划" : "新建计划";

  useEffect(() => {
    if (scroll.current) scroll.current.scrollTop = 0;
    heading.current?.focus({ preventScroll: true });
  }, [pageTitle]);

  function back() {
    if (busy) return;
    if (library==="edit") setLibrary("manage");
    else if (library==="manage") {setLibrary("choose");setTemplateMessage("");}
    else if (choosingTemplate && editing) setChoosingTemplate(false);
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
    void (async()=>{
      const items:Recipe[]=[];
      let cursor:number|null=0;
      while(active && cursor!==null){
        const page=await trading.templates(account.id,cursor);
        items.push(...page.items);
        cursor=page.next_cursor ?? null;
      }
      if(active){
        setTemplates(items);
        setPickedTemplate(items.find(t=>!templateNeedsBinding(t))?.template_id ?? items[0]?.template_id ?? "");
      }
    })().catch(e => {
      if (active) setTemplateMessage(errorMessage(e));
    }).finally(() => {
      if (active) setTemplateBusy(false);
    });
    return () => { active = false; };
  }, [choosingTemplate, templates, account.id, retryTemplates]);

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
    if (recipe?.body.steps[0]?.condition?.entry_shape &&
        [setCompare,setTimeframe,setMultiplier,setOnClose,setProtectFill,setChase,setBudget].some(field=>Object.is(field,setter)))
      setRecipe(undefined);
    setEntryEnabled(true);
    edit(setter, value);
  }

  function selectSymbol(value: string) {
    edit(setSymbol, value);
    setSpread(defaults[value]?.spread || "");
    setDeviation(defaults[value]?.deviation || "");
    const source=account.exit_sources?.[value];
    if (!symbol) {
      setRules(rebindRules(rules,source));
      setScale(rebindScale(scale,source));
      return;
    }
    setTarget("");
    setPoints([]);
    setSl("");
    setTp("");
    setLots("0.1");
    setRules(rules.map(rule => ({ ...rule, value: rule.unit === "r" || rule.managed_exit?.protection?.start==="r" ? rule.value : "",
      ...(rule.managed_exit?.candle?{managed_exit:{...rule.managed_exit,points:undefined,
        boundary:rule.managed_exit.boundary?{...rule.managed_exit.boundary,price:undefined,
          target:rule.managed_exit.boundary.stop==="fixed"?undefined:rule.managed_exit.boundary.target}:undefined,candle:source?
        {...source,timeframe:rule.managed_exit.candle.timeframe}:undefined}}:{}),
      ...(rule.action === "stop" ? { stop: "" } : {}) })));
    if (scale) setScale(rebindScale({ ...scale, stop: "", threshold: scale.unit === "r" ? scale.threshold : "" }, source));
  }

  function selectSide(value: string) {
    if (value !== "buy" && value !== "sell") return;
    setCompare("");
    edit(setSide, value);
    if (!side) return;
    setSl("");
    setTp("");
    if (recipe && templateSide(recipe) && templateSide(recipe) !== value) {
      setRecipe(undefined);
      setRules([]);
      setScale(undefined);
    } else if (scale) {
      setScale(scale.unit==="trend"?undefined:{ ...scale, stop: "" });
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
    setTemplateMessage("");
    setSide(nextSide);
    setRecipe(item);
    setEntryEnabled(true);
    const entry = item.body.steps[0];
    const shape = entry?.condition?.entry_shape;
    setMode(shape?.basis==="trend" || shape?.basis==="sma20_v1" ? shape.basis :
      entry?.condition?.kind==="candle_capture" ? "capture" : "pending");
    setOnClose(!!shape && (shape.trigger==="close" || ["buy","sell"].includes(entry.intent.order_type??"")));
    setOffset(!!shape?.multiplier);
    setTimeframe(shape?.timeframe ?? "H4");
    setCompare(shape?.direction ?? "");
    setChase(shape?.max_chase_atr ?? "0.3");
    setMultiplier(shape?.multiplier ?? "0.3");
    setProtectFill(!!shape?.protect_fill);
    setPoints([]); setTarget(""); setSl(""); setTp(""); setPendingKind("auto");
    deadlines.current={}; setHours("24"); setDays(item.body.management_end==="until_flat" && account.identity.environment==="demo"?"":"7");
    setBudget(item.body.steps.find(step => step.module === "entry")?.intent.sizing === "risk_budget_usd_v1");
    setRules(rebindRules(bound.rules,account.exit_sources?.[symbol]));
    setScale(rebindScale(bound.scale,account.exit_sources?.[symbol]));
    setEditing(true);
    setChoosingTemplate(false);
    touch();
  }

  const needsVerification = plan?.spec.steps[0]?.condition?.signal?.quality?.policy==="unverified";
  async function saveDraft(): Promise<Plan> {
    if (plan && savedEdit.current === editVersion.current) {
      if(!needsVerification)return plan;
      editVersion.current++;
    }
    if (!symbol || !side) throw new Error("请选择品种和持仓方向");
    if (!entryEnabled) {
      if(scale?.policy&&!rules.length&&instrument){
        const spec:Spec={schema_version:2,title:title.trim()||symbol+" · 待加入持仓",steps:[],expires_at:Date.now()+Number(days)*86400000,max_account_risk_usd:risk};
        addScale(spec,"",{symbol,order_type:side,open_price:""},scale,instrument.version,spread,deviation,loss);
        return persist(spec);
      }
      const duration = Number(managementHours ?? Number(days) * 24);
      exitSteps(rules, {symbol, rule_version: "", max_spread: "", max_deviation: "", max_loss_usd: ""}, "");
      return persist({
        ...initialDraft?.spec,
        schema_version: 2, title: title.trim() || managementTitle(symbol, side, rules),
        expires_at: Date.now() + duration * 3600000, max_account_risk_usd: initialDraft?.spec.max_account_risk_usd ?? "10", steps: [],
        management_rules: {
          symbol, side, hours: duration,
          rules: rules.map(rule => {
            const {unit,value,action,percent,stop,tp,lots,managed_kind,managed_exit,portions,defensive,group,group_key}=rule;
            const exit = ["all","part","fixed","third","portion"].includes(action);
            const unified = exit && (!!portions || managed_kind==="net_profit" || (group ?? !draftRules));
            return {...exitSettings(rule),unit,portions,defensive,value:value || undefined,action,percent,
            ...(exit ? {group:unified,group_key:unified ? group_key ?? crypto.randomUUID() : undefined} : {}),
            managed_kind,managed_exit,
            ...(action === "stop" ? {stop} : {}), ...(action === "broker_tp" ? {tp} : {}), ...(action === "fixed" ? {lots} : {})}; }),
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
      if (mode === "trend" && points.length!==2) throw new Error("请确认两个趋势线锚点");
      if (!curve && !(Number(target) > 0)) throw new Error("请填写挂单目标价");
      if (!(Number(sl) > 0)) throw new Error("请填写初始止损");
    }
    if (mode==="sma20_v1" && !smaFrames.includes(timeframe)) throw new Error("该品种和周期尚未通过 SMA20 验收");
    if (onClose && !(Number(chase) > 0)) throw new Error("请填写最大追入距离");
    if (!capture && !derived) throw new Error("请选择挂单方式");
    for (const [label, value] of [["单步风险上限", loss], ["账户累计风险上限", risk], ["最大点差", spread], ["最大成交偏离", deviation]])
      if (!(Number(value) > 0)) throw new Error(label + "须大于 0");
    if (!days) throw new Error("请重新选择管理期限，模板不会自动授权持续管理");
    if ((!deadlines.current.entry && !(Number(hours) > 0)) || (days!=="until_flat" && !deadlines.current.management && !(Number(days) > 0))) throw new Error("有效期须大于 0");
    const now = Date.now();
    const deadline = deadlines.current.entry ?? now + Number(hours) * 3600000;
    const until = days==="until_flat" ? null : deadlines.current.management ?? now + Number(days) * 86400000;
    let spec: Spec;
    if (capture) {
      if (until && until <= deadline) throw new Error("管理天数须覆盖挂单有效期");
      if (rules.some(rule => (rule.managed_kind && !["protection_v1","boundary_v1"].includes(rule.managed_kind)) || ["broker_tp", "clear_tp"].includes(rule.action)))
        throw new Error("回撤捕捉支持盘中价格、R 和止损保护规则。请调整规则，或在成交后给持仓设置这条规则。");
      const exits = exitSteps(rules, { symbol, rule_version: instrument.version, max_spread: spread,
        max_deviation: deviation, max_loss_usd: loss }, "entry");
      spec = {
        title: title.trim() || `${symbol} · ${timeframe} 回撤做${side==="buy"?"多":"空"}`,
        schema_version: 2, expires_at: until, entry_deadline: deadline,
        max_account_risk_usd: risk, notify_ntfy: true,
        steps: [{
          id: "entry", module:"entry",
          condition: { kind: "candle_capture", source: "candle_capture_v1",
            capture: { ...captureSource!, timeframe, max_chase_atr: chase, trigger:onClose?"close":"intrabar", protect_fill:protectFill } },
          intent: { action: "open", symbol, rule_version: instrument.version, max_spread: spread,
            max_deviation: deviation, max_loss_usd: loss, order_type: side + "_stop", lots,
            sizing: budget?"risk_budget_usd_v1":"fixed_lots_v1", entry_policy: "candle_capture_v2" },
        }, ...exits.map((step): Step => ({...step, module:step.intent.action==="modify"?"protection":"exit"}))],
      };
    } else {
      if (until && until <= deadline) throw new Error("管理天数须覆盖入场有效期");
      const intent = { action: "open" as const, symbol, rule_version: instrument.version, order_type: derived,
        lots, ...(budget ? {sizing: "risk_budget_usd_v1"} : {}), price: curve ? (points[1]?.price ?? quote?.bid ?? "") : target, sl, max_spread: spread, max_deviation: deviation, max_loss_usd: loss };
      const opening: Step[] = [{ id: "entry", module: "entry", intent: {...intent, ...(tp ? {tp} : {})} }];
      if (onClose || offset) {
        if (!signalSource) throw new Error("此品种没有唯一可用的自建行情源");
        opening[0].condition = {kind:"price_signal", source:"price_signal_v1", signal:{
          ...signalSource, timeframe, ...(curve ? {basis:mode,points} : {base:target}), direction:onClose ? direction : side === "buy" ? "above" : "below",
          ...(offset ? {multiplier} : {}), max_chase_atr:chase, window_minutes:recipe?.body.steps[0]?.condition?.entry_shape?.window_minutes ?? signal?.window_minutes ?? 5}};
      }
      const exits = exitSteps(rules, { symbol, rule_version: instrument.version, max_spread: spread,
        max_deviation: deviation, max_loss_usd: loss }, "entry");
      spec = {
        schema_version: 2,
        title: title.trim() || (recipe ? `${symbol} · ${recipe.name}` : `${symbol} · ${side === "buy" ? "买入" : "卖出"}${onClose ? "收盘确认" : "挂单"}`),
        entry_deadline: deadline, expires_at: until, max_account_risk_usd: risk, notify_ntfy: true,
        steps: opening,
      };
      for (const row of exits) spec.steps.push({ ...row, module: row.intent.action === "modify" ? "protection" : "exit" });
      if (scale) addScale(spec, "entry", { symbol, order_type: side, open_price: target, position: { initial_sl: sl } },
        scale, instrument.version, spread, deviation, loss);
      if (recipe) {
        const bound = recipe.body.steps[0]?.module === "entry" ? spec.steps : exits;
        spec.template_source = { template_id: recipe.template_id, version: recipe.version, instances: [bound.map(s => s.id)] };
      }
    }
    if(until===null) {
      if(!spec.steps.some(s=>s.module==="exit" || s.module==="protection"))throw new Error("持续管理需要保护或平仓规则");
      spec.management_end="until_flat";
    }
    if (capture && scale) addScale(spec,"entry",{symbol,order_type:side,open_price:target},scale,instrument.version,spread,deviation,loss);
    if(scale?.policy)bindScope(spec,scale);
    if (capture && recipe) {
      spec.template_source = {template_id:recipe.template_id, version:recipe.version, instances:[spec.steps.map(s=>s.id)]};
    }
    if (restored) {
      spec.notify_ntfy = restored.spec.notify_ntfy;
      spec.idea = restored.spec.idea;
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
    if (saved.spec.steps.length) {
      deadlines.current = {entry: saved.spec.entry_deadline ?? saved.spec.expires_at ?? undefined,
        management: saved.spec.entry_deadline ? saved.spec.expires_at ?? undefined : undefined};
    }
    setPlan(saved);
    savedEdit.current = keys.current.version;
    setDirty(false);
    changed();
    return saved;
  }

  async function saveForReview() {
    const saved = await saveDraft();
    const preview = await trading.previewEntry(account.id, saved.id);
    if (preview.plan_id !== saved.id || preview.version !== saved.version || preview.digest !== saved.digest) {
      throw new Error("计划已更新，请从计划页重新审阅");
    }
    if (preview.issues.length) {
      throw new Error(preview.steps?.find(s => s.error?.message)?.error?.message || preview.issues.join("、"));
    }
    setActivation(preview.activation);
    setQueue(preview.exit_queue);
    setEstimate(entryEstimate(preview));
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
    return <section ref={page} className="trading-full-page plan-entry-page mobile-controls" data-library={choosingTemplate?library:undefined}
      aria-labelledby={headingId} data-mobile-overlay="true" data-mobile-dirty={dirty || busy || undefined}>
      <header className="trading-full-header">
        <HeaderIconButton icon={ArrowLeft} label={library!=="choose"?"返回":stage === "review" && !plan?.approved_version ? "返回修改"
          : choosingTemplate && editing ? "返回新建计划" : draftRules ? "返回计划详情" : "返回计划列表"} disabled={busy} onClick={back} />
        <div className="plan-entry-heading">
          <h1 id={headingId} ref={heading} tabIndex={-1}>{pageTitle}</h1>
          {!choosingTemplate ? identity : library==="choose" ? <small>只复制规则，不复制订单和执行记录</small> :
            library==="edit" && <small>只保存规则，不更改已批准的计划</small>}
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
    if(library==="edit") return layout(<div className="template-library template-editor">
      <TemplateEditor account={account} item={editTemplate} online={online} busy={busy} setBusy={setBusy} back={back}
        done={(saved,archive)=>{
          const remaining=(templates??[]).filter(t=>t.template_id!==saved.template_id);
          setTemplates(archive?remaining:[saved,...remaining]);
          if(!archive || pickedTemplate===saved.template_id)setPickedTemplate(archive?remaining[0]?.template_id??"":saved.template_id);
          setTemplateMessage("");setLibrary("manage");
        }}/>
    </div>);
    const manage=library==="manage";
    return layout(<div className="template-library">
      {templateMessage && <p role="alert" className="mobile-inline-error">{templateMessage}</p>}
      {templateBusy ? <p role="status">正在读取模板…</p> : !templates ?
        <Button variant="outline" onClick={()=>retry(n=>n+1)}>重新读取</Button> :
        <TemplateList items={templates} selected={selectedTemplate} manage={manage}
          open={item=>{
            if(item && item.template_id===recipe?.template_id){
              setTemplateMessage("当前计划正在使用此模板。请先返回编辑页清除模板，再更新或归档。");
              return;
            }
            setTemplateMessage("");setEditTemplate(item);setLibrary(item?"edit":"manage");
          }}
          select={item=>{setPickedTemplate(item.template_id);setTemplateMessage("");}}
          manual={()=>{setTemplateMessage("");setEditing(true);setChoosingTemplate(false);}}/>}
    </div>,manage ? <Button onClick={()=>{setEditTemplate(undefined);setLibrary("edit");}}>新建模板</Button> :
      <Button type="button" disabled={templateBusy || !selectedTemplate || templateNeedsBinding(selectedTemplate)}
        onClick={() => { if (selectedTemplate) chooseTemplate(selectedTemplate); }}>使用模板</Button>);
  }

  if (stage === "review" && plan) {
    return layout(<div className="mobile-trading entry-approval">
      {plan.entry_summary && <p>{plan.entry_summary.text}</p>}
      {estimate && <p>{estimate}</p>}
      <ExitQueueReview queue={queue}/>
      <PlanSummary spec={plan.spec} remaining={remaining} />
      {plan.spec.steps.filter(s=>s.condition?.scale).map(s=>
        <ScaleReview tick={account.snapshot.instruments?.find(i=>i.symbol===s.intent.symbol)?.tick_size} key={s.id} accountId={account.id} spec={plan.spec} step={s}/>)}
      {!result && <p className="more-description">
        {plan.approved_version===plan.version ? "已批准。启动值守后，OMS 会按批准的规则等待执行条件。"
          : activation?.enabled ? "批准后立即开始值守，满足条件时可直接挂单或成交。" : "批准后锁定本版规则。可稍后在计划页启动值守。"}
      </p>}
      {result && <ReviewNotice title={result}/>}
      {error && <ReviewNotice title={error} tone="error"/>}
    </div>, result ? undefined : plan.approved_version===plan.version
      ? <Button disabled={expired || busy || !online} onClick={() => void perform(enable)}>启动值守</Button>
      : activation?.enabled ? <>
        <Button variant="outline" disabled={expired || busy || !online} onClick={()=>void perform(approve)}>仅批准</Button>
        <Button disabled={expired || busy || !online} onClick={()=>void perform(async()=>{
          const result=await session.approveAndStart(account.id,plan,activation);
          changed();openSaved(result);
        })}>批准并启动值守</Button>
      </> : <Button disabled={expired || busy || !online} onClick={() => void perform(approve)}>批准计划</Button>);
  }

  const hasRules = entryEnabled || rules.length > 0 || !!scale;
  const scopeReady = !!symbol && !!side;
  const entrySummary = entryEnabled ? [
    capture ? `${timeframe} 回撤做${side==="buy"?"多":"空"}` : phrase || "挂单入场",
    lots && `${budget ? "上限 " : ""}${lots} 手`,
  ].filter(Boolean).join(" · ") : undefined;
  function submit(review: boolean) {
    if (!hasRules || !online || busy || (!scopeReady && (entryEnabled || !scale))) return;
    if (!entryEnabled) {
      if (scale && (!scale.policy||rules.length||review)) {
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
        <strong>{scopeReady ? symbol+" · "+(side==="buy"?"多仓":"空仓") : "计划范围"}</strong>
        {!initialDraft && <Button type="button" variant="plain" className="plan-template-action" disabled={busy} onClick={() => setChoosingTemplate(true)}>
          <LayoutTemplate size={16} aria-hidden="true" />套用模板
        </Button>}
      </div>
      <div className="plan-editor-scope trading-field-pair">
        <Field><FieldLabel htmlFor="plan-symbol">品种</FieldLabel><MobileSelect id="plan-symbol" label="品种" placeholder="选择品种"
          disabled={busy} value={symbol} onChange={selectSymbol} items={symbols.map(value => ({ value, label: value }))} /></Field>
        <Field><FieldLabel htmlFor="plan-side">持仓方向</FieldLabel><MobileSelect id="plan-side" label="持仓方向" placeholder="选择方向"
          disabled={busy} value={side} onChange={selectSide} items={holdingSides} /></Field>
      </div>
      {(draftRules || (!entryEnabled && rules.length > 0 && !scale)) && <Field className="plan-editor-name">
        <FieldLabel htmlFor="management-title">计划名称</FieldLabel><Input id="management-title" maxLength={120}
          disabled={busy} value={title} onChange={e => edit(setTitle, e.target.value)} placeholder="选填" />
      </Field>}
      {restored?.spec.template_source && <p className="more-description">修改后将保存为独立规则，原模板保持不变。</p>}
      {recipe && <p className="trading-review">已套用模板：<strong>{recipe.name}</strong> · v{recipe.version}
        <Button type="button" variant="plain" disabled={busy}
          onClick={() => { setRecipe(undefined); setRules([]); setScale(undefined); touch(); }}>清除模板</Button></p>}
      <div className="plan-editor-modules">
        <PlanModule name="entry" summary={entrySummary} open={openModule === "entry"} onToggle={moduleToggle("entry")} disabled={busy || !!draftRules}>
          <Field><FieldLabel htmlFor="plan-title">计划名称</FieldLabel><Input id="plan-title" maxLength={120} disabled={busy}
            value={title} placeholder="选填" onChange={e => edit(setTitle, e.target.value)} /></Field>
          <Field><FieldLabel htmlFor="plan-mode">入场方式</FieldLabel><MobileSelect id="plan-mode" disabled={busy || !!recipe}
              label="入场方式" value={mode} onChange={v => {
                if (v === "capture" && scale && !scale.policy) {
                  setError("请先移除加仓规则，再改为回撤捕捉");
                  return;
                }
                if(v==="sma20_v1" && !smaFrames.includes(timeframe))setTimeframe(smaFrames[0]);
                editEntry(setMode, v as EntryMode);
                setOffset(false); setProtectFill(false); setOnClose(v==="trend" || v==="sma20_v1");
                setStage("form");
              }} items={[{ value: "pending", label: "指定价格" },
                { value: "capture", label: "回撤捕捉" },
                ...(signalSource && !signalSource.composite_id.startsWith("mt4-btc:") ? [{value:"trend",label:"趋势线"}]:[]),
                ...(smaFrames.length ? [{value:"sma20_v1",label:"均线 SMA20"}]:[])]} /></Field>
          {capture ? <>
            <div className="trading-field-pair">
              <Field><FieldLabel htmlFor="plan-timeframe">周期</FieldLabel><MobileSelect id="plan-timeframe" disabled={busy}
                label="回撤周期" value={timeframe} onChange={v => editEntry(setTimeframe, v)}
                items={[...(account.identity.environment === "demo" ? ["M1"] : []), "H1", "H4", "D1"].map(v => ({ value: v, label: v }))} /></Field>
              {field("plan-chase", "最大追入距离（ATR 倍数）", chase, setChase)}
            </div>
            <div className="trading-field-pair">
              <Field><FieldLabel>触发方式</FieldLabel><MobileSelect label="触发方式" disabled={busy}
                value={onClose?"close":"touch"} onChange={v=>editEntry(setOnClose,v==="close")}
                items={[{value:"touch",label:"盘中触发"},{value:"close",label:"收盘确认"}]} /></Field>
              <Field><FieldLabel>成交柱保护</FieldLabel><MobileSelect label="成交柱保护" disabled={busy}
                value={protectFill?"once":"off"} onChange={v=>editEntry(setProtectFill,v==="once")}
                items={[{value:"off",label:"不调整"},{value:"once",label:"仅收紧一次"}]} /></Field>
            </div>
          </> : <>
            {!recipe && !curve && <div className="trading-field-pair">
              <Field><FieldLabel>触发方式</FieldLabel><MobileSelect label="触发方式" disabled={busy}
                value={onClose?"close":"touch"} onChange={v=>editEntry(setOnClose,v==="close")}
                items={[{value:"touch",label:"盘中触发"},{value:"close",label:"收盘确认"}]} /></Field>
              <Field><FieldLabel>价格偏移</FieldLabel><MobileSelect label="价格偏移" disabled={busy}
                value={offset?"atr":"none"} onChange={v=>editEntry(setOffset,v==="atr")}
                items={[{value:"none",label:"无"},{value:"atr",label:"ATR14"}]} /></Field>
            </div>}
            {(onClose || offset) && <div className="trading-field-pair">
              <Field><FieldLabel>参考周期</FieldLabel><MobileSelect label="参考周期" disabled={busy} value={timeframe}
                onChange={v=>editEntry(setTimeframe,v)}
                items={(mode==="sma20_v1"?smaFrames:entryFrames).map(value=>({value,label:value}))} /></Field>
              {offset && field("plan-offset","ATR 倍数",multiplier,setMultiplier)}
              {onClose && <Field><FieldLabel>收盘条件</FieldLabel><MobileSelect label="收盘条件" disabled={busy}
                value={direction} onChange={v=>editEntry(setCompare,v)}
                items={[{value:"above",label:curve?"上穿":"高于"},{value:"below",label:curve?"下穿":"低于"}]} /></Field>}
              {onClose && field("plan-chase","最大追入距离（ATR 倍数）",chase,setChase)}
            </div>}
            {mode==="trend" && signalSource && <>
              <Button type="button" variant="outline" disabled={!side||busy} onClick={()=>setPicking(true)}>
                {points.length===2?"查看或修改趋势线":"选择趋势线锚点"}</Button>
              {picking&&<ExitLinePicker symbol={symbol} side={side} candle={{...signalSource,timeframe}} value={points}
                frames={entryFrames} close={()=>setPicking(false)} apply={(value,frame)=>{
                  previousAnchorKey.current=anchorKeyFor(frame);
                  if(frame!==timeframe)editEntry(setTimeframe,frame);
                  editEntry(setPoints,value);
                  setPicking(false);
                }}/>}
            </>}
            {!curve && field("plan-target", offset || onClose ? "基准价" : "挂单目标价", target, setTarget)}
            {!onClose && !offset && <>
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
              {field("plan-tp", "止盈（选填）", tp, setTp, false)}
            </div>
          </>}
            <div className="trading-field-pair">
              <Field><FieldLabel htmlFor="plan-sizing">手数方式</FieldLabel>
                <MobileSelect id="plan-sizing" label="手数方式" disabled={busy || !!recipe}
                  value={budget ? "risk" : "fixed"} onChange={v => editEntry(setBudget, v === "risk")}
                  items={[{value:"risk", label:"按允许亏损"}, {value:"fixed", label:"固定手数"}]} />
              </Field>
              {field("plan-lots", budget ? "手数上限" : "手数", lots, setLots)}
            </div>
          <div className="plan-entry-callout" aria-live="polite">
            <strong>{capture ? `${timeframe} · ${onClose?"收盘确认后市价入场":"滚动挂单"}` : onClose ? "收盘确认" : "挂单方式"}</strong>
            {capture ? <p>{side==="buy"?"前高上方买入，前低下方止损":"前低下方卖出，前高上方止损"}，两侧各留 0.3 × ATR14。
              {timeframe === "M1" && " M1 仅用于模拟账户快速验收。"} {!captureSource && " 此品种没有唯一可用的自建行情源。"}</p>
              : <p>{phrase || (hasRecentQuote ? "填写方向与目标价，或手动选择挂单方式。" : "暂无最新报价，请手动选择挂单方式。")}</p>}
            {hasRecentQuote && quote && <small>Bid {formatPrice(quote.bid)} · Ask {formatPrice(quote.ask)} · {quote.observed_at ? displayTime(quote.observed_at, true) : "时间未知"}</small>}
          </div>
          <div className="trading-field-pair">
            <Field><FieldLabel htmlFor="plan-hours">入场有效（小时）</FieldLabel><MobileSelect id="plan-hours" disabled={busy} label="挂单有效小时"
              value={hours} onChange={v => { deadlines.current.entry = undefined; editEntry(setHours, v); }} items={[...(deadlines.current.entry ? [{value:"saved", label:displayTime(deadlines.current.entry)}] : []), ...hoursOptions.map(v => ({ value: v, label: v + " 小时" }))]} /></Field>
            <Field><FieldLabel htmlFor="plan-days">管理有效天数</FieldLabel><MobileSelect id="plan-days" placeholder="请重新选择" disabled={busy} label="管理有效天数"
              value={days} onChange={v => { deadlines.current.management = undefined; edit(setDays, v); }} items={[...(deadlines.current.management ? [{value:"saved", label:displayTime(deadlines.current.management)}] : []), ...dayOptions.map(v => ({ value: v, label: v + " 天" })),...(account.identity.environment==="demo"?[{value:"until_flat",label:"至全部平仓"}]:[])]} /></Field>
          </div>
          {field("plan-loss", "允许亏损 USD", loss, setLoss)}
          <TradingDisclosure title="执行限制" meta={`${loss || "—"} USD`}>
            {account.identity.currency === "CHF" && symbol !== "BTCUSD" && <p className="more-description">风险上限以 USD 填写，按券商 USDCHF Bid 换算。</p>}
            <div className="trading-field-pair">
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
          context={{unbound:!entryEnabled,symbol,side,indicators:account.stop_indicators?.[symbol],source:account.exit_sources?.[symbol],currency:account.identity.currency,legacyCapture:entryEnabled && capture}}
          open={openModule === "protection"} onToggle={moduleToggle("protection")} disabled={busy} />
        {rules.some(r=>r.portions) && <p className="more-description">{rules.filter(r=>r.portions).length} 条条件 · 先触发的 {rules.find(r=>r.portions)?.portions} 条各平 1 份</p>}
        <PlanModule name="add" summary={scaleSummary(scale)} open={openModule === "add"} onToggle={moduleToggle("add")} disabled={busy || !!draftRules}>
          {!entryEnabled && <Button type="button" variant="outline" disabled={!online || busy} onClick={() => setManagement(true)}>
            选择原仓并设置加仓
          </Button>}
          {!side ?
            <p className="more-description">请先选择持仓方向。</p> :
            <ScaleInRules limits={{account:account.id,tick:instrument?.tick_size,version:instrument?.version??"",spread,deviation,loss,risk,lots}} source={signalSource} key={symbol + side + String(!!scale)} order={{ symbol, order_type: side, open_price: target, position: { initial_sl: sl } }}
              disabled={busy} valueAtStart={scale} change={editScale} />}
        </PlanModule>
        <PlanRuleModule name="exit" rules={rules} change={editRules}
          context={{lotStep:instrument?.lot_step,lotMin:instrument?.lot_min,entryLots:entryEnabled && !budget?lots:undefined,unbound:!entryEnabled,symbol,side,indicators:account.stop_indicators?.[symbol],source:account.exit_sources?.[symbol],currency:account.identity.currency,legacyCapture:entryEnabled && capture}}
          open={openModule === "exit"} onToggle={moduleToggle("exit")} disabled={busy} />
      </div>
      {draftSaved && <p role="status" className="more-description">{needsVerification?"草稿已保存 · 行情待核验，恢复后请重新核验":"草稿已保存"}</p>}
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    </form>
  </div>, !entryEnabled && rules.length > 0 && !scale
    ? <Button type="submit" form={formId} disabled={busy || !online || !scopeReady}>{busy ? "保存中…" : "保存计划"}</Button>
    : <>
    <Button type="button" variant="outline" disabled={busy || !online || !hasRules || !scopeReady || (draftSaved && !needsVerification)} onClick={() => submit(false)}>{needsVerification?"重新核验":"保存草稿"}</Button>
    <Button type="submit" form={formId} disabled={busy || !online || !hasRules || !scopeReady}>{busy ? "处理中…" : "审阅计划"}</Button>
  </>);
}
