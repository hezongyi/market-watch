import PlanValidation from "./PlanValidation";
import { useTradingEnvironment } from "./environment";
import {useTradingSnapshot} from "./tradingSnapshots";
import WatchReview, {type EntryQuote} from "./WatchReview";
import {notificationStatus} from "./WatchCard";
import {OrderParts} from "./OrderParts";
import {validParts,splitLots} from "./lotAllocation";
import AtrFields, { AtrToggle } from "./AtrFields";
import {CandleStopFields,defaultStop,shiftName,stopText,useStopPrice} from "./CandleStopFields";
import type { CandleStop } from "./trading";
import { OpeningReview, useOpeningContext } from "./OpeningReview";
import { pendingSide, type OpeningChoice, type OpeningEstimate } from "./opening";
import { acceptsEntryPick } from "./chartData";
import { ReviewNotice } from "./ReviewNotice";
import ExitQueueReview, { type ExitQueue } from "./ExitQueueReview";
import { rebindRules, rebindScale } from "./recipeBinding";
import { entryEstimate, useEntryRemaining } from "./entryReview";
import { restoreEntry } from "./entryDraft";
import { useEffect, useId, useRef, useState, type ReactNode } from "react";
import { ArrowLeft, LayoutTemplate, Pencil, Crosshair, TrendingDown, Waypoints, Plus, Minus, CircleCheck, ArrowUpRight, ArrowDownRight, Zap } from "lucide-react";
import { ApiError, errorMessage } from "../../api";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Field, FieldLabel } from "../components/ui/field";
import MobileSelect from "../MobileSelect";
import MobileSheet from "../MobileSheet";
import { MobileConfirm, useOverlayBack } from "../WatchOverlays";
import { displayLocalTime, displayTime } from "../displayTime";

import { PlanSummary } from "./TradingPlanSheet";
import { exitSettings, exitSteps, type Rule } from "./PositionRules";
import {bindScope,ScaleReview} from "./ScalePolicyEditor";
import ScaleInRules, { pendingScale, addScale, type ScaleIn } from "./ScaleInRules";
import { bindRecipe, templateNeedsBinding } from "./recipeBinding";
import { TemplateList, TemplateEditor } from "./TemplateLibrary";
import { PlanModule, PlanRuleModule, scaleSummary, type PlanModuleName } from "./PlanModules";
import TradingDisclosure from "./TradingDisclosure";
import type { ManagementPlanDraft } from "./HoldingHandoff";
import { type Account, type Plan, type Recipe, type Spec, type Step } from "./trading";

import TrendLineEditor from "./TrendLineEditor";
import {RuleFrame} from "./TrendCard";
import type {ExitLinePoint} from "./trading";
import { entryPreview, useEntryBars, type EntryMode } from "./entryPreview";
import EntryChart from "./EntryChart";
import { ToggleGroup, ToggleGroupItem } from "../components/ui/toggle-group";
import { useEntryOffset } from "./useEntryOffset";
import { fresh } from "./directOpenSizing";
import "./plan-entry.css";

function supportedTemplate(item:Recipe){
  return item.body.steps[0]?.condition?.entry_shape?.basis!=="sma20_v1";
}

const legacySymbols = ["EURUSD", "XAUUSD", "USDCAD", "BTCUSD"];
const defaults: Record<string, { spread: string; deviation: string }> = {
  EURUSD: { spread: "0.00030", deviation: "0.00020" },
  XAUUSD: { spread: "1.50", deviation: "1.00" },
  USDCAD: { spread: "0.00035", deviation: "0.00020" },
  BTCUSD: { spread: "75", deviation: "50" },
};
const hoursOptions = ["1", "4", "12", "24", "48", "72", "168", "336", "720"];
const dayOptions = ["30", "60", "90", "180", "365"];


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
  return pendingSide[type]+" · "+target;
}

function templateSide(recipe?: Recipe) {
  const first = recipe?.body.steps[0];
  const side = first?.module === "entry" ? first.intent.order_type : "";
  if (!side) return undefined;
  if (side.startsWith("buy")) return "buy";
  if (side.startsWith("sell")) return "sell";
  return undefined;
}

// Decimal string shifts keep the approved price distance exact across unit changes.
function shiftDecimal(value:string, places:number){
  if(!/^\d+(\.\d*)?$/.test(value))return value;
  const [whole, fraction=""]=value.split(".");
  const digits=whole+fraction;
  const cut=whole.length+places;
  const left=cut<=0?"0":digits.slice(0,cut).padEnd(cut,"0").replace(/^0+(?=\d)/,"");
  const right=("0".repeat(Math.max(0,-cut))+digits.slice(Math.max(0,cut))).replace(/0+$/,"");
  return right?left+"."+right:left;
}

export default function PlanEntryPage({ preset, session, account, identity, templateStart, initialDraft, online, changed, close, openSaved, renderManagement }: {
  account: Account; identity: ReactNode; templateStart: boolean;
  preset?:import("./chartDraft").ChartPreset;
  initialDraft?: Plan;
  session: import("./trading").TradingSession;
  online: boolean; changed(): void; close(): void; openSaved(plan: Plan): void;
  renderManagement(draft: ManagementPlanDraft, stateChanged: (dirty: boolean, busy: boolean) => void): ReactNode;
}) {
  const { trading, virtual, startLabel, now: businessNow } = useTradingEnvironment();
  const watch=account.watch_v1===true;
  const symbols=watch?(account.snapshot.instruments??[]).filter(i=>i.trade_allowed&&account.trend_pending?.symbols?.[i.symbol]?.gtc?.rolling&&
    (account.exit_sources?.[i.symbol]||account.capture_sources?.[i.symbol])).map(i=>i.symbol):legacySymbols;
  const instruments = (account.snapshot.instruments || []).filter(i => symbols.includes(i.symbol));
  const form = initialDraft?.spec.entry_draft_v1;
  const [touchMode] = useState(account.touch_entry_v1===true || initialDraft?.spec.entry_policy?.mode==="touch_v1");
  const [parts,setParts]=useState(String(initialDraft?.spec.entry_policy?.parts??3));
  const [legacyConfirmed,setLegacyConfirmed]=useState(false);
  const needsConversion=touchMode && !!initialDraft && !initialDraft.spec.entry_policy && !legacyConfirmed;
  function availableTemplate(item:Recipe){
    const first=item.body.steps[0], shape=first?.condition?.entry_shape;
    return supportedTemplate(item)&&(!touchMode||first?.module!=="entry"||
      (shape?.trigger!=="close"&&!["buy","sell"].includes(first.intent.order_type??"")
        &&(!shape?.trend_pending_v1||shape.trend_pending_v1.missed==="wait")));
  }
  const extended = !!account.entry_editor_v1;
  const restored = restoreEntry(initialDraft);
  const original = restored?.intent??initialDraft?.spec.pending_scale?.intent, signal = restored?.signal, captureRule = restored?.capture;
  const draftRules = initialDraft?.spec.management_rules;
  const [activation,setActivation]=useState<import("./trading").Activation>();
  const page = useRef<HTMLElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const formId = useId(), headingId = useId();
  const [choosingTemplate, setChoosingTemplate] = useState(!watch&&templateStart);
  const [editing, setEditing] = useState(!templateStart);
  const [discard, setDiscard] = useState(false);
  const templateKey="templates:"+account.id;
  const {value:previousTemplates}=useTradingSnapshot<Recipe[]>(templateKey,session.snapshots);
  const [templates, setTemplates] = useState<Recipe[]>();
  const [templateMessage, setTemplateMessage] = useState("");
  const [templateBusy, setTemplateBusy] = useState(false);
  const [library,setLibrary]=useState<"choose"|"manage"|"edit">("choose");
  const [editTemplate,setEditTemplate]=useState<Recipe>();
  const [retryTemplates,retry]=useState(0);
  const [pickedTemplate, setPickedTemplate] = useState("");
  const [recipe, setRecipe] = useState<Recipe | undefined>(form?.recipe);
  const [entryEnabled, setEntryEnabled] = useState(watch || !!restored || !!form || !!preset);
  const [openModule, setOpenModule] = useState<PlanModuleName | undefined>(restored||form||preset?"entry":undefined);
  const [title, setTitle] = useState(() => form ? initialDraft!.spec.title : restored ? restored.spec.title : draftRules && initialDraft?.spec.title !== managementTitle(draftRules.symbol, draftRules.side, draftRules.rules)
    ? initialDraft?.spec.title ?? "" : "");
  const [management, setManagement] = useState(false);
  const [managementDirty, setManagementDirty] = useState(false);
  const [managementBusy, setManagementBusy] = useState(false);
  const [managementHours, setManagementHours] = useState(draftRules ? String(draftRules.hours) : undefined);
  const [symbol, setSymbol] = useState(form?.symbol ?? preset?.symbol ?? (original?.symbol ?? draftRules?.symbol ?? (instruments.length === 1 ? instruments[0].symbol : "")));
  const [mode, setMode] = useState<EntryMode>(form?.mode ?? (preset?.points?"trend":captureRule?"capture":signal?.basis==="trend" || signal?.basis==="sma20_v1"?signal.basis:watch?"trend":"pending"));
  const [side, setSide] = useState<"buy" | "sell" | "">(form?.side ?? preset?.side ?? (original ? original.order_type?.startsWith("buy")?"buy":"sell" : draftRules?.side ?? ""));
  const [points,setPoints]=useState<ExitLinePoint[]>(form?.points ?? preset?.points ?? (signal?.points ?? []));
  const [picking,setPicking]=useState(false);
  const [target, setTarget] = useState(form?.target ?? preset?.target ?? ((signal?.base ?? original?.price) ?? ("")));
  const [naming,setNaming]=useState(false);
  const [showTp,setShowTp]=useState(form?.showTp ?? (!!original?.tp));
  const [protectFill, setProtectFill] = useState(form?.protectFill ?? ((captureRule?.protect_fill) ?? (false)));
  const rollingAvailable = touchMode || !!account.trend_pending;
  const [onClose, setOnClose] = useState(form?.onClose ?? (!!preset?.points && !rollingAvailable || ((restored ? captureRule?.trigger==="close" || (!!signal && !signal.trend_pending_v1 && !original?.order_type?.endsWith("_stop")) : undefined) ?? (false))));
  const savedBuffer=captureRule?.entry_offset_v1;
  const [captureOffset,setCaptureOffset]=useState(form?.captureOffset??savedBuffer?.enabled??true);
  const [capturePeriod,setCapturePeriod]=useState(form?.capturePeriod??String(savedBuffer?.enabled?savedBuffer.period:14));
  const [captureMultiple,setCaptureMultiple]=useState(form?.captureMultiple??(savedBuffer?.enabled?savedBuffer.multiplier:"0.3"));
  const [offset, setOffset] = useState(form?.offset ?? (!!signal?.multiplier));
  const [atrPeriod,setAtrPeriod] = useState(form?.atrPeriod ?? String(signal?.offset_atr_period ?? 14));
  const [multiplier, setMultiplier] = useState(form?.multiplier ?? ((signal?.multiplier) ?? ("0.3")));
  const [compare, setCompare] = useState(form?.compare ?? ((signal?.direction) ?? ("")));
  const [queue,setQueue] = useState<ExitQueue>();
  const [priorThreshold,setPriorThreshold] = useState<string>();
  const [blockedReview,setBlockedReview] = useState("");
  const [reviewQuote,setReviewQuote]=useState<EntryQuote>();
  const [estimate, setEstimate] = useState("");
  const [pendingKind, setPendingKind] = useState(form?.pendingKind ?? ((original?.order_type?.split("_")[1]) ?? ("auto")));
  const [sl, setSl] = useState(form?.sl ?? initialDraft?.spec.steps[0]?.capture_fixed_sl ?? ((original?.sl) ?? ("")));
  const [tp, setTp] = useState(form?.tp ?? ((original?.tp) ?? ("")));
  const [lots, setLots] = useState(form?.lots ?? ((original?.lots) ?? (watch?"":"0.1")));
  const [budget, setBudget] = useState(form?.budget ?? ((original ? original.sizing==="risk_budget_usd_v1" : undefined) ?? (!watch)));
  const deadlines = useRef<{entry?: number; management?: number}>({entry:form?.entry ?? restored?.spec.entry_deadline ?? undefined, management:form?.management ?? restored?.spec.expires_at??undefined});
  const [hours, setHours] = useState(form?.hours ?? (restored?"saved":"168"));
  const [chosenDays, setDays] = useState(form?.days ?? (restored?.spec.management_end==="until_flat"?"until_flat":restored?"saved":undefined));
  const [timeframe, setTimeframe] = useState(form?.timeframe ?? preset?.frame ?? ((captureRule?.timeframe ?? signal?.timeframe) ?? (watch?"H1":"H4")));
  const [chase, setChase] = useState(form?.chase ?? ((signal?.max_chase_atr ?? captureRule?.max_chase_atr) ?? ("0.3")));
  const [loss, setLoss] = useState(form?.loss ?? ((original?.max_loss_usd) ?? (watch?"":"10")));
  const [risk, setRisk] = useState((initialDraft?.spec.max_account_risk_usd) ?? (watch?"":"50"));
  const [spread, setSpread] = useState(form?.spread ?? ((original?.max_spread) ?? (defaults[symbol]?.spread || "")));
  const [deviation, setDeviation] = useState(form?.deviation ?? ((original?.max_deviation) ?? (defaults[symbol]?.deviation || "")));
  const [rules, setRules] = useState<Rule[]>(form?.rules ?? (restored?.rules ?? draftRules?.rules ?? []));
  const continuousAvailable = account.until_flat_available===true && (account.identity.environment==="demo" || (watch && touchMode));
  const days = touchMode && entryEnabled ? "until_flat" : chosenDays ?? (entryEnabled && rules.length && continuousAvailable ? "until_flat" : "30");
  const draftDays = Number(days) > 0 ? Number(days) : 30;
  const [scale, setScale] = useState<ScaleIn | undefined>(form?.scale ?? (restored?.scale??pendingScale(initialDraft?.spec)));
  const [stage, setStage] = useState<"form" | "review">("form");
  const [plan, setPlan] = useState(initialDraft);
  const remaining = useEntryRemaining(stage==="review" && plan ? plan.spec.entry_deadline : undefined);
  const expired = !!plan?.spec.entry_deadline && plan.spec.entry_deadline <= businessNow();
  const [result, setResult] = useState("");
  const [draftSaved, setDraftSaved] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const keys = useRef({ save: crypto.randomUUID(), approve: crypto.randomUUID(), submit: crypto.randomUUID(),
    version: -1, request: undefined as { account_id: string; plan_id?: string; expected_version: number; idempotency_key: string; opening_choice?:OpeningChoice; entry_terms?:{hours?:number;days?:number}; spec: Spec } | undefined });
  const editVersion = useRef(0);
  const savedEdit = useRef(-1);
  const [dirty, setDirty] = useState(!!preset);
  const quote = account.snapshot.quotes?.[symbol];
  const instrument = instruments.find(i => i.symbol === symbol);
  const captureSource = account.capture_sources?.[symbol] ?? account.exit_sources?.[symbol];
  const capture = mode === "capture";
  const curve = mode === "trend" || mode === "sma20_v1";
  const hasRecentQuote = online && fresh(quote,businessNow());
  const editingEntry=(watch||openModule==="entry")&&!choosingTemplate&&stage==="form";
  const [,refreshQuote]=useState(0);
  useEffect(()=>{
    if(!editingEntry||!quote||!hasRecentQuote)return;
    const timer=window.setTimeout(()=>refreshQuote(n=>n+1),quote.observed_at+15001-businessNow());
    return ()=>window.clearTimeout(timer);
  },[editingEntry,hasRecentQuote,quote?.observed_at]);
  const smaFrames=account.entry_indicators?.[symbol] ?? [];
  const signalSource = account.exit_sources?.[symbol] ?? captureSource;
  const [confirmedSource, setConfirmedSource] = useState(form?.source_revision ?? initialDraft?.spec.steps[0]?.stop_source?.revision_id ?? signal?.revision_id ?? captureRule?.revision_id);
  const anchorKeyFor = (frame:string) => JSON.stringify([account.id,symbol,side,frame,mode]);
  const anchorKey = anchorKeyFor(timeframe);
  const entryFrames = [...(!watch&&account.identity.environment==="demo"?["M1"]:[]),"H1","H4","D1"];
  const previousAnchorKey = useRef(anchorKey);
  useEffect(()=>{
    if (previousAnchorKey.current !== anchorKey) {
      previousAnchorKey.current = anchorKey;
      setPoints([]);setPicking(false);
    }
  },[anchorKey]);
  const rolling = mode==="trend" && !onClose;
  const capability = account.trend_pending?.symbols?.[symbol];
  const canChase = !touchMode && account.trend_pending?.current && capability?.can_chase;
  const savedRolling = form?.trend_pending_v1 ?? signal?.trend_pending_v1;
  const [missed,setMissed]=useState(savedRolling?.missed??"wait");
  const [maxR,setMaxR]=useState(savedRolling?.max_chase_r??"0.2");
  const [windowMinutes,setWindowMinutes]=useState(String(savedRolling?.window_minutes??5));
  const [invalidPrice,setInvalidPrice]=useState(savedRolling?.invalidation?.price??"");
  const [invalidDirection,setInvalidDirection]=useState(savedRolling?.invalidation?.direction??"above");
  const [invalidFrame,setInvalidFrame]=useState<"H1"|"H4"|"D1"|"touch">(savedRolling?.invalidation?.timeframe??"touch");
  const rollingPolicy:import("./trading").TrendPending = {
    missed,...(missed==="chase"?{max_chase_r:maxR,window_minutes:Number(windowMinutes)}:{}),
    ...(invalidPrice?{invalidation:{price:invalidPrice,direction:invalidDirection,
      ...(invalidFrame==="touch"?{confirmation:"touch" as const}:{confirmation:"close" as const,timeframe:invalidFrame})}}:{})
  };
  const direction = rolling ? ((side==="buy") !== (pendingKind==="limit") ? "above" : "below") : compare || (side === "buy" ? "above" : "below");
  const lineSummary=rolling ? "滚动挂单 · 每根收盘重算" : mode==="trend"?`收盘${direction==="above"?"上穿":"下穿"}后市价${side==="buy"?"买入":"卖出"}`:undefined;
  const eligible=!touchMode && !!account.opening_editor_v2 && (entryEnabled||editingEntry) && mode==="pending" && !onClose;
  const opening=useOpeningContext(account.id,symbol,eligible&&online&&!plan?.approved_version);
  const [choice,setChoice]=useState<OpeningChoice>((initialDraft?.spec.opening_policy_v3??initialDraft?.spec.opening_policy_v2)?.choice??{strategy:"original_only"});
  const [policyDirty,setPolicyDirty]=useState(false);
  const [openingEstimates,setOpeningEstimates]=useState<OpeningEstimate[]>();
  const reference=opening?.reference;
  const referenceQuote = reference ? {bid:reference.bid??reference.close!,ask:reference.ask??reference.close!}
    : quote && (!account.opening_editor_v2||hasRecentQuote) && quote.observed_at > 0 && quote.observed_at <= businessNow() &&
    +quote.bid > 0 && +quote.ask >= +quote.bid ? quote : undefined;
  const derived = !side ? "" : rolling ? side+(pendingKind==="limit"?"_limit":"_stop") : onClose ? side : offset ? side + "_stop" : pendingKind === "auto" ? pendingType(side, target, referenceQuote)
    : `${side}_${pendingKind}`;
  const gtc = account.trend_pending?.gtc;
  const gtcKind = capture && side ? side+"_stop" : derived;
  const gtcIssue = touchMode && (entryEnabled || editingEntry) ? (
    gtc?.reason || (!gtc?.admitted || gtc.missing.length || !account.trend_pending?.current ||
        account.trend_pending.format < gtc.required || !capability?.gtc
      ? "等待核实当前连接的长期挂单能力"
      : rolling && !capability.gtc.rolling ? capability.gtc.rolling_reason || "当前品种未开放长期滚动挂单"
      : gtcKind && !capability.gtc.kinds.includes(gtcKind) ? "当前品种不支持此类长期挂单" : null)
  ) : null;
  const phrase = !side ? "请选择持仓方向" : rolling ? `${timeframe} 趋势线滚动挂单 · ${pendingSide[derived]}` : curve ? `${timeframe} 收盘${direction==="above"?"上穿":"下穿"}${mode==="trend"?"趋势线":"SMA20"}后市价${side==="buy"?"买入":"卖出"}` : onClose ? `${timeframe} 收盘${direction === "above" ? "高于" : "低于"}门槛后市价${side === "buy" ? "买入" : "卖出"}`
    : offset ? "在基准价向突破方向偏移 ATR 后挂单" : pendingPhrase(derived, target);
  const source=capture?captureSource:signalSource;
  const savedStop=form?.initial_stop_v1??initialDraft?.spec.steps[0]?.initial_stop_v1;
  const [stopMode,setStopMode]=useState<"auto"|"fixed"|"candle"|"legacy">(savedStop?"candle":
    form?.capture_fixed||initialDraft?.spec.steps[0]?.capture_fixed_sl?"fixed":
    (form||restored)?capture?"legacy":"fixed":"auto");
  const [customStop,setCustomStop]=useState<CandleStop|undefined>(savedStop);
  const [showRoot,setShowRoot]=useState(false);
  const stopEnabled=!!account.candle_stop_v1&&mode!=="sma20_v1"&&!source?.composite_id.startsWith("mt4-btc:");
  const stopRule=stopMode==="candle"||(stopMode==="auto"&&stopEnabled&&(capture||onClose))?
    customStop??defaultStop(timeframe,capture||onClose?1:0):undefined;
  const legacy=capture&&!stopRule&&stopMode!=="fixed";
  const [compareLegacy,setCompareLegacy]=useState(legacy);
  const [pipInput,setPipInput]=useState<string>();
  const pipPlaces=symbol==="XAUUSD"?2:["EURUSD","USDCAD"].includes(symbol)?4:0;
  function setStop(value:CandleStop|undefined){
    if(recipe)setRecipe(undefined);
    if(value)setCustomStop(value);
    if(value?.shift===0&&(choice.unit??"R")==="R")setChoice({strategy:"original_only"});
    setStopMode(value?"candle":"fixed"); setShowRoot(false);
    setEntryEnabled(true); touch();
  }
  const separate=!!stopRule&&showRoot&&timeframe!==stopRule.timeframe;
  const rootChart=useEntryBars(separate&&editingEntry&&online?source:undefined,stopRule?.timeframe??timeframe,undefined,true,{keepPreview:true});
  const sourceChanged = !!confirmedSource && confirmedSource !== source?.revision_id && (capture || rolling || onClose || offset || !!stopRule);
  const chartContext=()=>JSON.stringify([formId,account.id,account.identity.environment,initialDraft?.id,editVersion.current,symbol,instrument?.version,instrument?.tick_size,side,mode,timeframe,source?.composite_id,source?.revision_id,source?.calendar]);
  const {bars,previous:previousBars,empty:chartEmpty,failed:chartFailed,retry:retryChart}=useEntryBars(editingEntry&&symbol&&online?source:undefined,timeframe,mode==="trend"?points[0]?.start:undefined,true,{keepPreview:true});
  const chartRows=separate?rootChart.bars:bars;
  const flexible = extended && timeframe!=="M1" && !source?.composite_id.startsWith("mt4-btc:");
  const bufferPeriod=capture?capturePeriod:atrPeriod;
  const bufferMultiple=capture?captureMultiple:multiplier;
  const configurable=extended&&!source?.composite_id.startsWith("mt4-btc:");
  const needsOriginalBuffer = capture && !configurable &&
    (!captureOffset || Number(capturePeriod)!==14 || Number(captureMultiple)!==0.3);
  const invalidSource = sourceChanged || needsOriginalBuffer;
  const useServerAtr = (capture?captureOffset:offset) && flexible && !invalidSource;
  const offsetData = useEntryOffset(useServerAtr && editingEntry && online,account.id,symbol,
    source?.revision_id,timeframe,Number(bufferPeriod),bars?.at(-1)?.end);
  const inputs={account,symbol,side,mode,timeframe,points,target,sl,overrideStop:!legacy,tp,offset,captureOffset,multiplier:bufferMultiple,
    atrPeriod:Number(bufferPeriod),authoritative:useServerAtr ? offsetData ?? {} : undefined,
    above:onClose||rolling?direction==="above":side==="buy",onClose,deviation,budget,lots,loss,risk,groupLimit:scale?.limit,online};
  const calculationBars=invalidSource||!online ? [] : bars??[];
  const referenceEntry=stopRule||rolling?entryPreview(inputs,calculationBars,businessNow()).entry:0;
  const validDecimal=(v:string)=>/^\d{1,18}(\.\d{1,10})?$/.test(v)&&+v>0;
  const sizing=instrument&&Number.isFinite(referenceEntry)&&referenceEntry>0&&
    [lots,loss,risk,deviation,...(!capture&&tp?[tp]:[]),...(scale?.limit?[scale.limit]:[])].every(validDecimal)?
    {parts:touchMode&&validParts(parts)?Number(parts):undefined,exits:rules.map(r=>r.action==="portion"?{portions:r.portions??3}:
      r.action==="third"?{original_fraction:"1/3"}:
      r.action==="fixed"&&r.lots&&validDecimal(r.lots)?{lots:r.lots}:
      r.action==="part"&&validDecimal(r.percent)&&+r.percent<100?{original_fraction:shiftDecimal(r.percent,-2)}:
      undefined).filter(Boolean),rule_version:instrument.version,market:onClose,dynamic:budget,price:referenceEntry.toFixed(10),
      lots,max_loss_usd:loss,max_account_risk_usd:risk,max_deviation:deviation,
      tp:capture?undefined:tp||undefined,group_budget_usd:scale?.limit||undefined}:undefined;
  const rollingSource=rolling&&signalSource&&points.length===2?{...signalSource,timeframe,points,basis:"trend",direction,
    trend_pending_v1:rollingPolicy,...(offset?{multiplier,offset_atr_period:Number(atrPeriod)}:{})}:undefined;
  const root=useStopPrice(account.id,symbol,side,editingEntry&&online&&(stopEnabled||rolling)?source?.revision_id:undefined,
    stopRule,sizing,rollingSource,rolling?sl:undefined);
  const comparing=compareLegacy&&capture&&!!stopRule;
  const previousRoot=useStopPrice(account.id,symbol,side,comparing&&editingEntry&&online?source?.revision_id:undefined,
    comparing?defaultStop(timeframe,1):undefined,sizing?{...sizing,legacy_capture_sample:true}:undefined);
  const effectiveSL=stopRule?root?.sl??"":sl;
  const preview=entryPreview({...inputs,sl:effectiveSL},calculationBars,businessNow());
  if(rolling&&root?.trend)preview.entry=Number(root.trend.price);
  if((stopRule||rolling)&&sizing&&preview.estimate){
    const metrics=preview.estimate;
    metrics.lots=root?.budget?String(+root.budget.lots):undefined;
    metrics.risk=root?.budget?Number(root.budget.worst_risk).toFixed(2):undefined;
    if(root?.budget_error)metrics.error=root.budget_error;
    if(root?.budget)metrics.indicative=false;
  }
  const baseBar=bars?.at(-1);
  const captureBase=Number(side==="buy"?baseBar?.high:baseBar?.low);
  const displayLevel=(n:number)=>Number.isFinite(n)&&n>0?n.toFixed(preview.digits):"—";
  const method=rolling?"趋势线滚动挂单":onClose?"收盘后市价":capture?"滚动挂单":offset?"突破挂单":pendingSide[derived]||"券商挂单";
  const selectable=templates?.filter(availableTemplate);
  const selectedTemplate = selectable?.find(item => item.template_id === pickedTemplate);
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
        const offset:number=cursor;
        const page=await session.snapshots.request(templateKey+":"+offset,()=>trading.templates(account.id,offset));
        items.push(...page.items);
        cursor=page.next_cursor ?? null;
      }
      if(active){
        session.snapshots.put(templateKey,items);
        setTemplateBusy(false);
        setTemplates(items);
        setPickedTemplate(items.find(t=>availableTemplate(t)&&!templateNeedsBinding(t))?.template_id ?? items.find(availableTemplate)?.template_id ?? "");
      }
    })().catch(e => {
      if (!active) return;
      setTemplateBusy(false);
      setTemplateMessage(errorMessage(e));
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
    if(Object.is(setter,setSide)||Object.is(setter,setSymbol)||Object.is(setter,setMode)){
      setMissed("wait");setInvalidPrice("");
    }
    if(Object.is(setter,setPendingKind)&&value==="limit"&&missed==="chase")setMissed("wait");
    setter(value);
    if(stage==="form" && (Object.is(setter,setSymbol)||Object.is(setter,setSide)||Object.is(setter,setMode)||Object.is(setter,setPendingKind))){
      setChoice({strategy:"original_only"});setPolicyDirty(false);
    }
    touch();
  }

  function editEntry<T>(setter: (value: T) => void, value: T) {
    if(Object.is(setter,setSl))setStopMode("fixed");
    if (recipe?.body.steps[0]?.condition?.entry_shape &&
        [setCaptureOffset,setCapturePeriod,setCaptureMultiple,setCompare,setTimeframe,setAtrPeriod,setMultiplier,setOnClose,setProtectFill,setChase,setBudget].some(field=>Object.is(field,setter)))
      setRecipe(undefined);
    setEntryEnabled(true);
    edit(setter, value);
  }

  function selectSymbol(value: string) {
    setConfirmedSource(undefined);
    setPipInput(undefined);
    edit(setSymbol, value);
    setSpread(defaults[value]?.spread || "");
    setDeviation(defaults[value]?.deviation || "");
    const source=account.exit_sources?.[value];
    if (!symbol) {
      setRules(rebindRules(rules,source));
      setScale(rebindScale(scale,source));
      return;
    }
    setShowRoot(false);
    if(customStop?.minimum_distance)setCustomStop({...customStop,minimum_distance:undefined});
    setTarget("");
    setPoints([]);
    setSl("");
    setTp("");
    setShowTp(false);
    setLots(watch?"":"0.1");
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
    if(watch){setRules([]);if(side)setPoints([]);}
    if (!side) return;
    setSl("");
    setTp("");
    setShowTp(false);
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
    if(!availableTemplate(item))return;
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
    setCompareLegacy(entry?.condition?.kind==="candle_capture"&&!entry.capture_fixed&&!entry.initial_stop_v1);
    setPipInput(undefined);
    setCustomStop(entry?.initial_stop_v1);setShowRoot(false);
    setStopMode(entry?.initial_stop_v1?"candle":entry?.condition?.kind==="candle_capture"&&!entry.capture_fixed?"legacy":"fixed");
    setMode(shape?.basis==="trend" ? shape.basis :
      entry?.condition?.kind==="candle_capture" ? "capture" : "pending");
    setOnClose(!!shape && (shape.trigger==="close" || ["buy","sell"].includes(entry.intent.order_type??"")));
    const buf=shape?.entry_offset_v1;
    setCaptureOffset(buf?.enabled??true);
    setCapturePeriod(String(buf?.enabled?buf.period:14));
    setCaptureMultiple(buf?.enabled?buf.multiplier:"0.3");
    setOffset(!!shape?.multiplier);
    setTimeframe(shape?.timeframe ?? "H4");
    setCompare(shape?.direction ?? "");
    setChase(shape?.max_chase_atr ?? "0.3");
    setAtrPeriod(String(shape?.offset_atr_period ?? 14));
    setMultiplier(shape?.multiplier ?? "0.3");
    setProtectFill(!!shape?.protect_fill);
    setMissed("wait"); setInvalidPrice("");
    setPoints([]); setTarget(""); setSl(""); setTp(""); setShowTp(false); setPendingKind(entry?.intent.order_type?.endsWith("_limit")?"limit":"auto");
    if (!deadlines.current.entry && !dirty) setHours("168");
    if (item.body.management_end==="until_flat" && continuousAvailable) {
      deadlines.current.management=undefined; setDays("");
    }
    setBudget(item.body.steps.find(step => step.module === "entry")?.intent.sizing === "risk_budget_usd_v1");
    setRules(rebindRules(bound.rules,account.exit_sources?.[symbol]));
    setScale(rebindScale(bound.scale,account.exit_sources?.[symbol]));
    setEditing(true);
    setChoosingTemplate(false);
    touch();
  }

  const needsVerification = plan?.spec.steps[0]?.condition?.signal?.quality?.policy==="unverified";
  function checkTouch(){
    if(watch && (incompatible || !touchMode))throw Error("原草稿包含当前不开放的规则，请保留原稿并新建趋势线计划");
    if(!touchMode || !entryEnabled)return;
    if(!account.touch_entry_v1)throw Error("当前账户未开放触价计划，请刷新后核对");
    if(needsConversion||onClose||mode==="sma20_v1"||(rolling&&missed!=="wait"))
      throw Error("请先确认切换到长期触价挂单");
    if(!validParts(parts))throw Error("下单份数须为 1–10 的整数");
    if(scale&&(!scale.policy||scale.policy.repeat||scale.policy.once?.catch_up||
      scale.policy.once?.confirmation==="close"||!validParts(String(scale.policy.parts??""))))
      throw Error("请重新选择触价加仓方式及下单份数");
  }
  const touchPolicy={mode:"touch_v1" as const,parts:Number(parts)};
  async function saveInputs() {
    checkTouch();
    if (!extended || !entryEnabled || plan?.approved_version || mode==="sma20_v1") return saveDraft();
    if (!side || !symbol) throw new Error("请选择品种和持仓方向");
    if (plan && savedEdit.current === editVersion.current) return plan;
    return persist({schema_version:2, title:title.trim() || symbol+" · 入场计划", steps:[], expires_at:null,
      ...(touchMode?{entry_policy:touchPolicy,management_end:"until_flat" as const}:{}),
      max_account_risk_usd:risk, idea:initialDraft?.spec.idea, notify_ntfy:touchMode ? true : initialDraft?.spec.notify_ntfy ?? true, entry_draft_v1:{
        window_minutes:form?.window_minutes ?? signal?.window_minutes ?? 5,
        symbol,side,mode,timeframe,pendingKind,compare,onClose,...(rolling?{trend_pending_v1:rollingPolicy}:{}),offset,protectFill,captureOffset,capturePeriod,captureMultiple,budget,showTp,
        initial_stop_v1:stopRule,capture_fixed:capture&&!legacy&&!stopRule||undefined,target,sl,tp,lots,loss,spread,deviation,chase,multiplier,atrPeriod,hours:touchMode?"saved":hours,days,
        ...(touchMode?{}:deadlines.current),points,source_revision:confirmedSource ?? source?.revision_id,rules,scale,recipe,
      }});
  }

  async function saveDraft(): Promise<Plan> {
    checkTouch();
    if(touchMode&&entryEnabled&&!budget&&instrument&&!splitLots(lots,parts,instrument).length)
      throw Error("请核对总手数、每票最小量和手数步长");
    if (plan && savedEdit.current === editVersion.current) {
      if(!needsVerification && !plan.spec.entry_draft_v1)return plan;
      editVersion.current++;
    }
    if (!symbol || !side) throw new Error("请选择品种和持仓方向");
    if (!entryEnabled) {
      if(scale?.policy&&!rules.length&&instrument){
        const spec:Spec={schema_version:2,title:title.trim()||symbol+" · 待加入持仓",steps:[],expires_at:businessNow()+draftDays*86400000,max_account_risk_usd:risk};
        addScale(spec,"",{symbol,order_type:side,open_price:""},scale,instrument.version,spread,deviation,loss);
        return persist(spec);
      }
      const duration = Number(managementHours ?? draftDays * 24);
      exitSteps(rules, {symbol, rule_version: "", max_spread: "", max_deviation: "", max_loss_usd: ""}, "");
      return persist({
        ...initialDraft?.spec,
        schema_version: 2, title: title.trim() || managementTitle(symbol, side, rules),
        expires_at: businessNow() + duration * 3600000, max_account_risk_usd: initialDraft?.spec.max_account_risk_usd ?? "10", steps: [],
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
    if (offset && (!/^\d+$/.test(atrPeriod) || Number(atrPeriod)<2 || Number(atrPeriod)>200 ||
      (!flexible && Number(atrPeriod)!==14))) throw new Error(flexible?"ATR 周期请填 2 至 200 的整数":"此组合仅支持 ATR14");
    if (offset && !(Number(multiplier)>0)) throw new Error("请填写正数 ATR 倍数");
    if(stopRule&&(!source||!stopEnabled))throw new Error("请选择支持 K 线止损的自建行情");
    if(stopRule&&(!/^\d+(\.\d+)?$/.test(stopRule.atr_multiple)||stopRule.atr_period<2||stopRule.atr_period>200||
      (stopRule.minimum_distance!==undefined&&!(Number(stopRule.minimum_distance)>0))))throw new Error("请核对止损 ATR 和最小距离");
    if(capture&&!legacy&&!stopRule&&!(Number(sl)>0))throw new Error("请填写初始止损");
    if (sourceChanged) throw new Error("行情版本已变更，请重新确认行情与锚点");
    if (!instrument) throw new Error("缺少券商合约规则");
    setError("");
    if (!(Number(lots) > 0)) throw new Error(capture ? "请填写手数上限" : "请填写手数");
    if (capture) {
      if(needsOriginalBuffer)throw new Error("当前行情来源仅支持 0.3 × ATR14");
      if(captureOffset&&(!/^\d+$/.test(capturePeriod)||+capturePeriod<2||+capturePeriod>200||(!flexible&&+capturePeriod!==14)||!validDecimal(captureMultiple)))
        throw new Error("请核对回撤 ATR 周期及倍数");
      if (!captureSource) throw new Error("此品种没有唯一可用的自建行情源");
      if (!(Number(chase) > 0)) throw new Error("请填写最大追入距离（ATR 倍数）");
    } else {
      if (mode === "trend" && points.length!==2) throw new Error("请确认两个趋势线锚点");
      if (!curve && !(Number(target) > 0)) throw new Error("请填写挂单目标价");
      if (!stopRule&&!(Number(sl) > 0)) throw new Error("请填写初始止损");
    }
    if (mode==="sma20_v1" && !smaFrames.includes(timeframe)) throw new Error("该品种和周期尚未通过 SMA20 验收");
    if (rolling && missed==="chase" && !canChase) throw new Error(capability?.chase_reason || "当前品种无法有限追入，请重新选择");
    if (onClose && !(Number(chase) > 0)) throw new Error("请填写最大追入距离");
    if (!capture && !derived) throw new Error("请选择挂单方式");
    for (const [label, value] of [["单步风险上限", loss], ["账户累计风险上限", risk], ["最大点差", spread], ["最大成交偏离", deviation]])
      if (!(Number(value) > 0)) throw new Error(label + "须大于 0");
    if (!days) throw new Error("请重新选择管理期限，模板不会自动授权持续管理");
    if ((!touchMode && !deadlines.current.entry && !(Number(hours) > 0)) || (days!=="until_flat" && !deadlines.current.management && !(Number(days) > 0))) throw new Error("有效期须大于 0");
    const now = businessNow();
    const deadline = deadlines.current.entry ?? now + Number(hours) * 3600000;
    const until = days==="until_flat" ? null : deadlines.current.management ?? deadline + Number(days) * 86400000;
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
          id: "entry", module:"entry", initial_stop_v1:stopRule,capture_fixed_sl:!legacy&&!stopRule?sl:undefined,
          condition: { kind: "candle_capture", source: "candle_capture_v1",
            capture: { ...captureSource!, timeframe,
              entry_offset_v1:!configurable?undefined:!captureOffset?{enabled:false}:
                (+capturePeriod===14&&+captureMultiple===0.3&&!recipe?.body.steps[0]?.condition?.entry_shape?.entry_offset_v1&&!savedBuffer?.enabled)?
                undefined:{enabled:true,period:+capturePeriod,multiplier:captureMultiple},
              max_chase_atr: chase, trigger:onClose?"close":"intrabar", protect_fill:protectFill } },
          intent: { action: "open", symbol, rule_version: instrument.version, max_spread: spread,
            max_deviation: deviation, max_loss_usd: loss, order_type: side + "_stop", lots,
            sizing: budget?"risk_budget_usd_v1":"fixed_lots_v1", entry_policy: "candle_capture_v2" },
        }, ...exits.map((step): Step => ({...step, module:step.intent.action==="modify"?"protection":"exit"}))],
      };
    } else {
      if (until && until <= deadline) throw new Error("管理天数须覆盖入场有效期");
      const intent = { action: "open" as const, symbol, rule_version: instrument.version, order_type: derived,
        lots, ...(budget ? {sizing: "risk_budget_usd_v1"} : {}), price: curve ? (points[1]?.price ?? quote?.bid ?? "") : target, ...(stopRule?{entry_policy:"candle_initial_v1"}:{sl}), max_spread: spread, max_deviation: deviation, max_loss_usd: loss };
      const opening: Step[] = [{ id: "entry", module: "entry", initial_stop_v1:stopRule,intent: {...intent, ...(tp ? {tp} : {})} }];
      if (onClose || offset || rolling) {
        if (!signalSource) throw new Error("此品种没有唯一可用的自建行情源");
        opening[0].condition = {kind:"price_signal", source:"price_signal_v1", signal:{
          ...signalSource, timeframe, ...(curve ? {basis:mode,points} : {base:target}), ...(rolling?{trend_pending_v1:rollingPolicy}:{}), direction:onClose || rolling ? direction : side === "buy" ? "above" : "below",
          ...(offset ? {multiplier,...(Number(atrPeriod)!==14?{offset_atr_period:Number(atrPeriod)}:{})} : {}), max_chase_atr:rolling?"0.3":chase, window_minutes:rolling?5:recipe?.body.steps[0]?.condition?.entry_shape?.window_minutes ?? form?.window_minutes ?? signal?.window_minutes ?? 5}};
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
      if (scale) addScale(spec, "entry", { symbol, order_type: side, open_price: target, position: { initial_sl: effectiveSL } },
        scale, instrument.version, spread, deviation, loss);
      if (recipe) {
        const bound = recipe.body.steps[0]?.module === "entry" ? spec.steps : exits;
        spec.template_source = { template_id: recipe.template_id, version: recipe.version, instances: [bound.map(s => s.id)] };
      }
    }
    if(touchMode){
      spec.entry_policy=touchPolicy;
      spec.management_end="until_flat";
      delete spec.entry_deadline;
    } else if(until===null) {
      if(!spec.steps.some(s=>s.module==="exit" || s.module==="protection"))throw new Error("持续管理需要保护或平仓规则");
      spec.management_end="until_flat";
    }
    if (capture && scale) addScale(spec,"entry",{symbol,order_type:side,open_price:target},scale,instrument.version,spread,deviation,loss);
    if(scale?.policy)bindScope(spec,scale);
    if (capture && recipe) {
      spec.template_source = {template_id:recipe.template_id, version:recipe.version, instances:[spec.steps.map(s=>s.id)]};
    }
    if (form && initialDraft) {
      spec.idea=initialDraft.spec.idea;
      spec.notify_ntfy=initialDraft.spec.notify_ntfy;
    }
    if (restored) {
      spec.notify_ntfy = restored.spec.notify_ntfy;
      spec.idea = restored.spec.idea;
    }
    if(touchMode)spec.notify_ntfy=true;
    const selectable=eligible && opening?.status==="closed" && !opening.reason;
    if(eligible && !selectable && (policyDirty || (plan?.spec.opening_policy_v3??plan?.spec.opening_policy_v2) || choice.strategy!=="original_only"))
      throw new Error(opening?.reason||"开市策略待核验，请确认最新时段后再审阅");
    if(selectable && choice.dispatch_until!=null && choice.dispatch_until<=businessNow()) throw new Error("请选择未来有效的最晚派发时间");
    if(selectable && (choice.strategy==="chase"||choice.strategy==="improve") && !opening.market)
      throw new Error("当前终端无法核验市价偏离，请重新选择开市策略");
    return persist(spec,selectable ? {...choice,clock:opening.clock} : undefined);
  }

  async function persist(spec: Spec,opening_choice?:OpeningChoice) {
    const pending=keys.current.request;
    if (pending && (keys.current.version!==editVersion.current ||
        !!pending.spec.entry_draft_v1!==!!spec.entry_draft_v1)) {
      // Reconcile the original write before sending anything with another intent.
      const previous=await trading.save(pending);
      keys.current.request=undefined;
      setPlan(previous);
      savedEdit.current=keys.current.version;
      throw new Error("前一次保存已核对，请确认当前输入后重试");
    }
    if (keys.current.version !== editVersion.current || !keys.current.request) {
      keys.current.version = editVersion.current;
      keys.current.save = crypto.randomUUID();
      keys.current.approve = crypto.randomUUID();
      keys.current.submit = crypto.randomUUID();
      keys.current.request = { account_id: account.id, plan_id: plan?.id, expected_version: plan?.version ?? 0,
        idempotency_key: keys.current.save, spec, opening_choice,
        ...(extended && spec.entry_deadline && !plan?.approved_version && (hours!=="saved" || days!=="saved")
          ? {entry_terms:{hours:deadlines.current.entry?undefined:Number(hours),
              days:deadlines.current.management||days==="until_flat"?undefined:Number(days)}} : {}) };
    }
    let saved:Plan;
    try {
      saved = await trading.save(keys.current.request);
    } catch (e) {
      // Only a definitive rejection lets us switch from resolve to editor-only payload.
      if(e instanceof ApiError && [409,422].includes(e.status)) keys.current.request=undefined;
      throw e;
    }
    keys.current.request=undefined;
    if (saved.spec.steps.length) {
      if (saved.spec.entry_deadline) {
        setHours("saved");
        setDays(saved.spec.management_end==="until_flat"?"until_flat":"saved");
      }
      deadlines.current = {entry: saved.spec.entry_deadline ?? saved.spec.expires_at ?? undefined,
        management: saved.spec.entry_deadline ? saved.spec.expires_at ?? undefined : undefined};
    }
    if(spec.entry_policy?.mode==="touch_v1" && (saved.spec.entry_policy?.mode!=="touch_v1" ||
        saved.spec.entry_policy.parts!==spec.entry_policy.parts || saved.spec.management_end!=="until_flat" ||
        spec.steps.length!==saved.spec.steps.length ||
        spec.steps.some((s,i)=>!!s.cancel_entry_remainder!==!!saved.spec.steps[i].cancel_entry_remainder) ||
        saved.spec.entry_deadline!=null || saved.spec.expires_at!==null || saved.spec.opening_policy_v2 || saved.spec.opening_policy_v3))
      throw Error("服务端返回的挂单授权不一致，请重新打开草稿核对");
    if(saved.spec.entry_draft_v1 && !spec.entry_draft_v1) throw new Error("请重新打开草稿核对");
    setPlan(saved);
    savedEdit.current = keys.current.version;
    setDirty(false);
    changed();
    return saved;
  }

  async function holdForReview(message:string) {
    await saveInputs();
    setDraftSaved(true);
    setActivation(undefined);
    setBlockedReview(message+"。草稿已保存，请补齐后重新核验。");
    setStage("review");
  }

  async function saveForReview() {
    if (eligible && !opening && !plan?.approved_version) throw new Error("正在读取开市时段，请稍后重新审阅");
    if (eligible && opening?.status==="closed" && !opening.reason && !(plan?.spec.opening_policy_v3??plan?.spec.opening_policy_v2)
        && savedEdit.current===editVersion.current) editVersion.current++;
    if (extended && !plan?.approved_version && mode!=="sma20_v1") {
      const missing = [
        !instrument && "缺少券商合约",
        gtcIssue,
        (capture || curve || onClose || offset) && !source && "等待自建行情源",
        sourceChanged && source && "行情版本已变更，请确认新版本",
        !capture && !derived && "请选择挂单方式",
        !stopRule && (!capture||!legacy) && !(Number(sl)>0) && "请填写初始止损",
        !capture && !curve && !(Number(target)>0) && "请填写目标价",
        mode==="trend" && points.length!==2 && "请确认两个趋势线锚点",
      ].filter(Boolean);
      if(missing.length) return holdForReview(missing.join(" · "));
    }
    let saved:Plan;
    try {
      saved = await saveDraft();
    } catch (e) {
      if(!extended || plan?.approved_version || !(e instanceof ApiError) ||
        !["ANALYSIS_INPUT_PENDING","DRAWING_BINDING_CHANGED","SOURCE_BINDING_CHANGED","INSTRUMENT_CHANGED"].includes(e.code)) throw e;
      const message = errorMessage(e);
      return holdForReview(e.code==="ANALYSIS_INPUT_PENDING" && !/[一-鿿]/.test(message)
        ? timeframe+" · "+(offset ? "等待 ATR"+atrPeriod+" 参考柱确认" : "等待参考行情确认")
        : message);
    }
    setDraftSaved(true);
    const preview = await trading.previewEntry(account.id, saved.id);
    setOpeningEstimates(preview.opening_estimates);
    setPolicyDirty(false);
    if (preview.plan_id !== saved.id || preview.version !== saved.version || preview.digest !== saved.digest) {
      setActivation(undefined);
      setBlockedReview("版本已变化 · 当前 v"+saved.version+"，最新 v"+preview.version+"。请从计划页重新打开核对。");
      setStage("review");
      return;
    }
    setBlockedReview("");
    if (preview.issues.length) {
      const problem=preview.steps?.find(s => s.error?.message)?.error?.message || preview.issues.join("、");
      if(!extended)throw new Error(problem);
      if(preview.issues.includes("SOURCE_BINDING_CHANGED") && saved.spec.steps[0]?.condition?.signal?.multiplier) {
        setPriorThreshold(saved.spec.steps[0].intent.price);
        savedEdit.current = -1;
        setBlockedReview(problem+"。重新核验将按已确认参考柱生成新版本，请核对新门槛。");
      } else setBlockedReview(problem);
    }
    setActivation(preview.activation);
    setQueue(preview.exit_queue);
    setReviewQuote(preview.steps?.[0]);
    setEstimate(entryEstimate(preview,saved.spec.entry_policy?.parts));
    setStage("review");
  }

  async function approve() {
    if (!plan) return;
    const approved = await trading.approveEntry(account.id, plan, keys.current.approve,watch?activation:undefined);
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
    try { await fn(); } catch (e) {
      if(stage==="review" && plan && !plan.approved_version && !blockedReview && e instanceof ApiError &&
          ["REVIEW_CHANGED","VERSION_CONFLICT","SOURCE_BINDING_CHANGED"].includes(e.code)) {
        setActivation(undefined);
        setBlockedReview("审阅已失效，请重新核验");
        try {
          await saveForReview();
          setError("已重新核验，尚未批准。请确认最新条件。");
        } catch (refreshError) { setError(errorMessage(refreshError)); }
      } else setError(errorMessage(e));
    }
    finally { setBusy(false); }
  }

  function field(id: string, label: string, value: string, setter: (value: string) => void, required = true) {
    return <Field><FieldLabel htmlFor={id}>{label}</FieldLabel><Input id={id} inputMode="decimal" autoComplete="off"
      pattern="[0-9]{1,18}(\.[0-9]{1,10})?" title="请输入十进制数，最多 10 位小数" required={required}
      value={value} disabled={busy} onChange={e => editEntry(setter, e.target.value)} /></Field>;
  }

  function amount(id:string,label:string,value:string,set:(v:string)=>void,unit:string){
    return <div className="entry-amount"><Input id={id} aria-label={label} inputMode="decimal" autoComplete="off"
      required disabled={busy} value={value} onChange={e=>editEntry(set,e.target.value)}/><span>{unit}</span></div>;
  }

  function changeMode(next:string){
    if(next===mode||!(next==="pending"||next==="capture"||next==="trend"))return;
    if(capture&&protectFill){
      setError("原成交柱保护与入场绑定，请先在保护规则中转为独立保护");
      return;
    }
    if(next==="capture"&&scale&&!scale.policy){
      setError("请先移除加仓规则，再改为回撤捕捉");
      return;
    }
    if(stopMode==="legacy")setStopMode("auto");
    editEntry(setMode,next);
    setOffset(false);
    setProtectFill(false);
    setCompare("");
    setOnClose(next==="trend"&&!rollingAvailable);
    if(next==="trend")setPendingKind("stop");
  }

  function toggleTp(){
    if(showTp&&tp)editEntry(setTp,"");
    setShowTp(!showTp);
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
        {!choosingTemplate&&stage==="form"&&<>
          <HeaderIconButton icon={Pencil} label="编辑计划名称" disabled={busy} onClick={()=>setNaming(true)}/>
          {!watch&&!initialDraft&&<Button type="button" variant="plain" aria-label="套用模板" className="plan-template-action" disabled={busy} onClick={()=>setChoosingTemplate(true)}>
            <LayoutTemplate size={16} aria-hidden="true"/>模板
          </Button>}
        </>}
      </header>
      <MobileSheet title="计划名称" className="trading-sheet" open={naming} close={()=>setNaming(false)}>
        <Field><FieldLabel htmlFor="plan-title">计划名称</FieldLabel>
          <Input id="plan-title" maxLength={120} disabled={busy} value={title} placeholder="选填，留空自动命名" onChange={e=>edit(setTitle,e.target.value)}/>
        </Field>
        <div className="mobile-sheet-actions"><Button type="button" onClick={()=>setNaming(false)}>完成</Button></div>
      </MobileSheet>
      <div className="trading-full-scroll plan-entry-scroll" ref={scroll}>{content}</div>
      {actions && <footer className="plan-entry-actions">{actions}</footer>}
      {discard && <MobileConfirm title="放弃本次修改？" description="本次更改尚未保存，放弃后将丢失。"
        actionLabel="放弃修改" cancelLabel="继续编辑" destructive onClose={() => setDiscard(false)} onAccept={close} />}
      <MobileSheet title="选择持仓" className="trading-sheet" open={management}
        dirty={managementDirty} dismissible={!managementBusy} close={() => setManagement(false)}
        onClosed={() => { setManagementDirty(false); setManagementBusy(false); }}>
        {management && renderManagement({
          title, rules, scale, hours: managementHours ?? String(draftDays * 24), module: openModule, plan, symbol, side,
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

  const guard = rules[0];
  const incompatible=watch&&(!rolling||offset||!!scale||!!recipe||!!stopRule||budget||pendingKind==="limit"||
    !!invalidPrice||missed!=="wait"||!entryFrames.includes(timeframe)||!!draftRules||needsConversion||
    rules.length>1||!!guard&&(guard.action!=="be"||guard.managed_kind||guard.unit!==(side==="buy"?"above":"below"))||(!showTp&&!!tp));
  const allocation=instrument?splitLots(lots,parts,instrument):[];
  if(incompatible)return layout(<div className="mobile-trading"><p role="alert">原计划含当前未开放的规则或期限。保留原稿，请返回后新建趋势线触价计划。</p>
    {initialDraft&&<PlanSummary spec={initialDraft.spec}/>}</div>);
  if (choosingTemplate) {
    if(library==="edit") return layout(<div className="template-library template-editor">
      <TemplateEditor account={account} item={editTemplate} online={online} busy={busy} setBusy={setBusy} back={back}
        done={(saved,archive)=>{
          const remaining=(templates??[]).filter(t=>t.template_id!==saved.template_id);
          session.snapshots.put(templateKey,archive?remaining:[saved,...remaining]);
          setTemplates(archive?remaining:[saved,...remaining]);
          if(!archive || pickedTemplate===saved.template_id)setPickedTemplate(archive?remaining[0]?.template_id??"":saved.template_id);
          setTemplateMessage("");setLibrary("manage");
        }}/>
    </div>);
    const manage=library==="manage";
    return layout(<div className="template-library">
      {templateMessage && <p role="alert" className="mobile-inline-error">{templateMessage}</p>}
      {templateBusy && previousTemplates?.length ? <div inert aria-label="上次模板">
        <TemplateList items={manage?previousTemplates:previousTemplates.filter(availableTemplate)} manage={manage}
          select={()=>{}} open={()=>{}} manual={()=>{}}/>
      </div> : templateBusy ? <p role="status">正在读取模板…</p> : !templates ?
        <Button variant="outline" onClick={()=>retry(n=>n+1)}>重新读取</Button> :
        <TemplateList items={manage?templates:selectable} selected={selectedTemplate} manage={manage}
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
    if (blockedReview) return layout(<div className="mobile-trading entry-approval">
      <ReviewNotice title={blockedReview}/>
      {sourceChanged && <p>原行情版本 {confirmedSource} · 当前 {source?.revision_id ?? "不可用"}</p>}
      {plan.spec.entry_draft_v1 ? <><h3>{plan.spec.title}</h3>
        <p>{symbol} · {side==="buy"?"做多":"做空"} · {timeframe} · {phrase}</p>
        <p>基准价 {target || "待定"} · 止损 {sl || "待定"}{offset && " · "+multiplier+" × ATR"+atrPeriod}</p>
        <p>单笔预算 {loss} USD · 账户上限 {risk} USD</p></> : <PlanSummary spec={plan.spec}/>}
      {error && <ReviewNotice title={error} tone="error"/>}
    </div>, <><Button variant="outline" disabled={busy} onClick={back}>返回修改</Button>
      <Button disabled={busy||!online} onClick={()=>void perform(saveForReview)}>重新核验</Button></>);
    return layout(<div className="mobile-trading entry-approval">
      {priorThreshold && plan.spec.steps[0]?.condition?.signal?.multiplier && <p>
        原门槛 {priorThreshold} · 本次门槛 {plan.spec.steps[0].intent.price}
      </p>}
      {plan.entry_summary && <p>{plan.entry_summary.text}</p>}
      {stopRule&&<p className="more-description">{stopText(stopRule,side==="buy")} · 上限 {lots} 手。{onClose?"信号确认后锁定止损。":"换柱可能增减手数，撤换期间可能错过触价。断连时原挂单仍可能按上次确认值成交。"}</p>}
      {watch&&touchMode&&<WatchReview symbol={symbol} side={side} frame={timeframe} sl={sl} tp={tp}
        guard={guard?.value} quote={reviewQuote} notice={notificationStatus(account)}/>}
      {estimate && <p>{estimate}</p>}
      {watch&&touchMode&&<PlanValidation account={account} plan={plan} draft/>}
      <p className="more-description">{budget?"按批准预算与手数上限动态计算":"固定手数"} · 执行前核验风险{!touchMode&&!capture&&!onClose&&!(plan.spec.opening_policy_v3??plan.spec.opening_policy_v2)&&opening?.status!=="closed"?" · "+(opening?.reason??"仅挂单，越价需核对"):""}</p>
      {eligible&&<OpeningReview noRiskUnit={stopRule?.shift===0} context={opening} policy={(plan.spec.opening_policy_v3??plan.spec.opening_policy_v2)}
        stop={!!plan.spec.steps[0]?.intent.order_type?.endsWith("_stop")} choice={choice} estimates={openingEstimates}
        disabled={busy||!!plan.approved_version} dirty={policyDirty} tp={!!tp}
        change={v=>{setChoice(v);setPolicyDirty(true);touch();}}/>}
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
    </div>, result ? undefined : policyDirty ?
      <Button disabled={busy||!online} onClick={()=>void perform(saveForReview)}>重新核验开市策略</Button> : plan.approved_version===plan.version
      ? <Button disabled={expired || busy || !online} onClick={() => void perform(enable)}>启动值守</Button>
      : activation?.enabled ? <>
        {!virtual&&<Button variant="outline" disabled={expired || busy || !online} onClick={()=>void perform(approve)}>仅批准</Button>}
        <Button disabled={expired || busy || !online} onClick={()=>void perform(async()=>{
          const result=await session.approveAndStart(account.id,plan,activation);
          changed();openSaved(result);
        })}>{startLabel}</Button>
      </> : <Button disabled={expired || busy || !online} onClick={() => void perform(approve)}>批准计划</Button>);
  }

  const durationText=[
    hours==="saved"?displayTime(deadlines.current.entry,true):Number(hours)>=24?Number(hours)/24+" 天入场":hours+" 小时入场",
    days==="saved"?displayTime(deadlines.current.management,true):days==="until_flat"?"至全部平仓":days?"截止后管理 "+days+" 天":"请选择管理期限",
  ].join(" · ");
  const explanation = !side?"请选择持仓方向":!symbol?"请选择品种":
    (capture||onClose||offset)&&!source?"此品种没有唯一可用的自建行情源。":
    capture?(onClose?timeframe+" 收盘"+(side==="buy"?"高于门槛后市价买入":"低于门槛后市价卖出"):
      timeframe+" 每次收盘更新"+(side==="buy"?"买入":"卖出")+"挂单，首次突破后停止更新"):
    mode==="trend"&&points.length!==2?"请选择两个趋势线锚点":
    mode==="trend"?phrase+(offset?" · 每根收盘重算 "+multiplier+" × ATR"+atrPeriod+" 偏移":""):
    offset?timeframe+" "+(onClose?"收盘"+(direction==="above"?"高于":"低于"):"突破挂单")+" "+displayLevel(preview.entry)+(side==="buy"?" 买入":" 卖出"):
    phrase||(hasRecentQuote?"填写目标价，或手动选择挂单方式。":"暂无最新报价，请手动选择挂单方式。");
  const hasRules = entryEnabled || rules.length > 0 || !!scale;
  const scopeReady = !!symbol && !!side;
  const allowRestingReview=(account.identity.environment==="demo" || (watch && continuousAvailable)) && rolling && !hasRecentQuote &&
    capability?.trade_allowed && !account.blockers.length && capability.gtc?.rolling;
  const watchError=!watch?"":!symbol||!side?"请选择品种和方向":gtcIssue||(!instrument||points.length!==2?"请核对趋势线锚点":
    !validDecimal(loss)||!validDecimal(risk)?"请填写允许亏损和账户风险上限":
    !allowRestingReview&&(!hasRecentQuote||!capability?.gtc?.can_submit)?"等待新鲜报价及挂单许可":
    guard&&root?.trend&&(Number(guard.value)-Number(root.trend.price))*(side==="buy"?1:-1)<=0?"保本须在当前挂价的盈利方向":
    !validDecimal(sl)||!validParts(parts)||!allocation.length?"请核对固定止损、手数与份数":
    guard&&!validDecimal(guard.value??"")?"请填写保本触发价":showTp&&!validDecimal(tp)?"请填写固定止盈":
    guard&&showTp&&(+tp-Number(guard.value))*(side==="buy"?1:-1)<=0?"止盈必须比保本触发价更远":
    !root?.budget||!root?.trend||!root.estimated_at||businessNow()-root.estimated_at>=15000||root.estimated_at>businessNow()+3000?root?.message||root?.budget_error||"等待趋势线与风险核验":preview.estimate?.error||"");
  const entrySummary = watch&&!side?"请选择品种和方向":watch?[phrase,points.length===2&&root?.trend?.price||"待核验",lots&&lots+" 手",allocation.length?allocation.length+" 份":"请求 "+parts+" 份","止损 "+(sl||"待填")].filter(Boolean).join(" · "):entryEnabled ? [
    capture ? `${timeframe} 回撤做${side==="buy"?"多":"空"}` : phrase || "挂单入场",
    stopRule&&stopText(stopRule,side==="buy"),
    lots && `${budget ? "上限 " : ""}${lots} 手`,
  ].filter(Boolean).join(" · ") : undefined;
  function submit(review: boolean) {
    if(review&&watchError){setError(watchError);return;}
    if (!hasRules || !online || busy || (!scopeReady && (entryEnabled || !scale))) return;
    if (!entryEnabled) {
      if (scale && (!scale.policy||rules.length||review)) {
        setManagement(true);
        return;
      }
      void perform(async () => { openSaved(await saveDraft()); });
      return;
    }
    void perform(review ? saveForReview : async () => { await saveInputs(); setDraftSaved(true); });
  }

  const pairedLots=watch&&curve&&!budget&&!stopRule&&!capture;
  return layout(<div className="mobile-trading">
    <form id={formId} className="trading-form plan-editor" data-watch={watch} noValidate onSubmit={e => { e.preventDefault(); submit(true); }}>
      <div className="plan-editor-scope">
        <MobileSelect id="plan-symbol" label="品种" placeholder="选择品种" disabled={busy}
          value={symbol} onChange={selectSymbol} items={symbols.map(value => ({ value, label: value }))}/>
        <ToggleGroup className="entry-segment entry-side" aria-label="持仓方向" value={side?[side]:[]}
          disabled={busy} onValueChange={v=>{if(v.length)selectSide(v[0])}}>
          <ToggleGroupItem value="buy"><ArrowUpRight size={16}/>做多</ToggleGroupItem>
          <ToggleGroupItem value="sell"><ArrowDownRight size={16}/>做空</ToggleGroupItem>
        </ToggleGroup>
      </div>
      {title&&<button type="button" className="entry-name" disabled={busy} onClick={()=>setNaming(true)}>{title}</button>}
      {restored?.spec.template_source && <p className="more-description">修改后将保存为独立规则，原模板保持不变。</p>}
      {recipe && <p className="trading-review">已套用模板：<strong>{recipe.name}</strong> · v{recipe.version}
        <Button type="button" variant="plain" disabled={busy}
          onClick={() => { setRecipe(undefined); setRules([]); setScale(undefined); touch(); }}>清除模板</Button></p>}
      <div className="plan-editor-modules">
        <PlanModule name="entry" summary={entrySummary} badge={method} open={openModule === "entry"} onToggle={moduleToggle("entry")} disabled={busy || !!draftRules}>
          <div className="entry-editor">
            {!watch&&<ToggleGroup className="entry-modes" aria-label="入场方式" disabled={busy||!!recipe} value={[mode]}
              onValueChange={v=>{if(v.length)changeMode(v[0])}}>
              <ToggleGroupItem value="pending"><Crosshair/>指定价格</ToggleGroupItem>
              <ToggleGroupItem value="capture"><TrendingDown/>回撤捕捉</ToggleGroupItem>
              <ToggleGroupItem value="trend" disabled={!signalSource||signalSource.composite_id.startsWith("mt4-btc:")}><Waypoints/>趋势线</ToggleGroupItem>
            </ToggleGroup>}
            {mode==="sma20_v1"&&<p className="more-description">原计划 · SMA20 收盘确认</p>}
            {needsConversion&&<div className="trading-review">
              原版计划保留原授权。切换将移除收盘市价、追入、开市策略和原期限，请重新审阅。
              <Button type="button" variant="outline" disabled={busy||mode==="sma20_v1"}
                onClick={()=>{setOnClose(false);setMissed("wait");setRecipe(undefined);setLegacyConfirmed(true);touch();}}>改为长期触价挂单</Button>
            </div>}
            {!touchMode&&(!curve||mode==="trend"&&rollingAvailable)&&(!recipe||capture)&&<ToggleGroup className="entry-segment" aria-label="触发方式" disabled={busy}
              value={[onClose?"close":"touch"]} onValueChange={v=>{if(v.length)editEntry(setOnClose,v[0]==="close")}}>
              <ToggleGroupItem value="touch">{curve?"滚动挂单":"盘中触发"}</ToggleGroupItem>
              <ToggleGroupItem value="close">收盘确认</ToggleGroupItem>
            </ToggleGroup>}
            {gtcIssue ? <p role="status">{gtcIssue}，可先保存草稿。</p>
              : touchMode && capability?.gtc?.reason && <p role="status">{capability.gtc.reason}，恢复后方可提交挂单。</p>}
            {touchMode&&side&&<small>{side==="buy"?"买单看 Ask":"卖单看 Bid"} · {hasRecentQuote?side==="buy"?quote?.ask:quote?.bid:"等待有效报价"} · 图表仅供参考，成交以券商回执为准</small>}
            {rolling&&!watch&&<p className="more-description">{!touchMode&&account.trend_pending && (!account.trend_pending.admitted||account.trend_pending.format<11)?"当前值守版本仅支持保存草稿。":""}换柱后重算目标，撤换期间可能错过成交。断线时原挂单仍可能成交。</p>}
            {(capture||onClose||rolling)&&<div className="trading-field-pair">
              {rolling&&!watch&&<MobileSelect label="挂单方式" disabled={busy||!side} value={pendingKind==="limit"?"limit":"stop"}
                onChange={v=>editEntry(setPendingKind,v)} items={["stop","limit"].map(value=>({value,label:pendingSide[side+"_"+value]||value}))}/>}
              <Field>{!watch&&<FieldLabel htmlFor="plan-timeframe">参考周期</FieldLabel>}
                <RuleFrame segmented={watch} hasLine={mode==="trend"&&points.length===2} id="plan-timeframe" label={capture?"回撤周期":"参考周期"} disabled={busy||capture&&protectFill} value={timeframe}
                  onChange={v=>editEntry(setTimeframe,v)} items={(mode==="sma20_v1"?smaFrames:entryFrames).map(value=>({value,label:value}))}/>
              </Field>
              {!capture&&onClose&&<Field><FieldLabel>收盘条件</FieldLabel><MobileSelect label="收盘条件" disabled={busy}
                  value={direction} onChange={v=>editEntry(setCompare,v)}
                  items={[{value:"above",label:curve?"上穿":"高于"},{value:"below",label:curve?"下穿":"低于"}]}/></Field>}
            </div>}
            {capture&&protectFill&&<small>原成交柱保护与本周期绑定。调整周期前，请先在保护规则中转为独立保护。</small>}
            {sourceChanged&&<Button type="button" variant="outline" disabled={!source||busy}
              onClick={()=>{setPoints([]);edit(setConfirmedSource,source?.revision_id);}}>
              {source?"行情版本已变更，确认新版本并清空旧锚点":"等待原行情版本"}</Button>}
            {mode==="trend"&&signalSource&&<>
              {separate&&<EntryChart symbol={symbol} side={side} ruleFrame={timeframe} timeframe={timeframe}
                bars={bars} previous={previousBars} source={signalSource} tick={instrument?.tick_size} online={online}
                preview={preview} points={points} context={chartContext()} actions={[]} retry={retryChart} loadError={chartFailed}
                empty={chartEmpty} lineSummary={lineSummary} pick={side&&!busy&&!sourceChanged?()=>setPicking(true):undefined}/>}
              {picking&&<TrendLineEditor symbol={symbol} side={side} candle={{...signalSource,timeframe}} value={points}
                accountId={account.id} tick={instrument?.tick_size} identity={chartContext()} module="entry"
                summary={lineSummary!} direction={direction==="above"?"above":"below"} online={online&&!busy&&!sourceChanged} snapshot={bars??previousBars}
                frames={entryFrames} close={()=>setPicking(false)} apply={(value,frame)=>{
                  previousAnchorKey.current=anchorKeyFor(frame);
                  if(frame!==timeframe)editEntry(setTimeframe,frame);
                  setConfirmedSource(signalSource.revision_id);
                  editEntry(setPoints,value);
                  setPicking(false);
                }}/>}
            </>}
            <EntryChart ruleFrame={timeframe} stopFrame={stopRule?.timeframe} stopBar={stopRule?root:undefined} previous={separate?rootChart.previous:previousBars} bars={source&&online?chartRows:[]} symbol={symbol} side={side} timeframe={separate?stopRule!.timeframe:timeframe}
              online={online} source={source} tick={instrument?.tick_size} loadError={separate?rootChart.failed:chartFailed} empty={separate?rootChart.empty:chartEmpty} retry={separate?rootChart.retry:retryChart}
              context={chartContext()}
              base={offset?target:undefined} caption={capture?"回撤捕捉":!onClose&&!offset?"看图周期":undefined}
              actions={separate||capture||mode==="sma20_v1"||busy?[]:[
                ...(!curve?[{field:"target" as const,label:offset||onClose?"基准价":"目标价",value:target}]:[]),
                ...(!stopRule?[{field:"sl" as const,label:"止损",value:sl}]:[]),...(!watch?[{field:"tp" as const,label:"止盈",value:tp}]:[])]}
              apply={pick=>{
                const {field,price:value}=pick;
                if(separate||(stopRule&&field==="sl")||!online||busy||!side||capture||mode==="sma20_v1"||(curve&&field==="target")||!bars||!source||!acceptsEntryPick(pick,chartContext(),instrument?.tick_size,bars,timeframe,source.revision_id))return false;
                if(watch&&field==="tp")return false;
                if(field==="tp")setShowTp(true);
                if(({target,sl,tp})[field]!==value)editEntry(({target:setTarget,sl:setSl,tp:setTp})[field],value);
                if(!matchMedia("(prefers-reduced-motion: reduce)").matches)window.setTimeout(()=>page.current?.querySelector("#plan-"+field)?.animate?.(
                  [{boxShadow:"0 0 0 2px var(--accent)"},{boxShadow:"none"}],{duration:900}),200);
                return true;
              }}
              preview={preview} points={!separate&&mode==="trend"?points:undefined}
              lineSummary={!separate?lineSummary:undefined}
              pick={!separate&&mode==="trend"&&side&&signalSource&&!busy&&!sourceChanged?()=>setPicking(true):undefined}/>
            {capture?<div className="entry-offset capture-offset">
              {side?<>
                <div>参考柱{side==="buy"?"高点":"低点"} <strong>{displayLevel(captureBase)}</strong></div>
                <AtrToggle label="ATR 偏移" checked={captureOffset} disabled={busy||!configurable} onChange={v=>editEntry(setCaptureOffset,v)}/>
                {captureOffset&&<AtrFields scope="入场" disabled={busy||!configurable} period={capturePeriod} multiple={captureMultiple}
                  onPeriod={flexible?v=>editEntry(setCapturePeriod,v):undefined} onMultiple={v=>editEntry(setCaptureMultiple,v)}/>}
                {needsOriginalBuffer&&<Button type="button" variant="outline" disabled={busy} onClick={()=>{
                  setRecipe(undefined);
                  setCapturePeriod("14");
                  setCaptureMultiple("0.3");
                  editEntry(setCaptureOffset,true);
                }}>使用原规则 0.3 × ATR14</Button>}
                {configurable&&!flexible&&captureOffset&&+capturePeriod!==14&&<Button type="button" variant="outline" disabled={busy} onClick={()=>editEntry(setCapturePeriod,"14")}>使用 ATR14</Button>}
                <div className="entry-calculation" data-calculated={preview.entry>0}><div><span>{onClose?"确认门槛":"预计挂单价"}</span>
                  <strong>{displayLevel(preview.entry)}</strong></div>
                  <small>{needsOriginalBuffer?"当前行情来源仅支持原规则，请确认后再试算":preview.captureProblem?preview.captureProblem:!captureOffset?"无偏移":preview.atr&&preview.entry>0?
                    (side==="buy"?"+ ":"− ")+(pipPlaces?(Math.abs(preview.entry-captureBase)*10**pipPlaces).toFixed(1)+" pip":displayLevel(Math.abs(preview.entry-captureBase))):
                    offsetData?.message||"等待已确认 ATR，仍可保存草稿"}</small></div>
                {legacy&&<div>止损 · {side==="buy"?"前低 −":"前高 +"} 0.3 ATR14 <strong>{displayLevel(preview.stop)}</strong></div>}
                {preview.reference&&<small>试算{preview.atrSource && " · "+preview.atrSource} · 参考柱收盘 {displayTime(preview.reference,true)}{baseBar?.end===preview.reference && !baseBar.complete && !!baseBar.observed_minutes && ` · ${baseBar.observed_minutes} 根 M1`}</small>}
              </>:<span>请选择持仓方向</span>}
              {timeframe==="M1"&&<small>M1 仅用于模拟账户快速验收。</small>}
            </div>:<>
              <div className="trading-field-pair entry-prices">
                {!curve&&field("plan-target",offset||onClose?"基准价":"挂单目标价",target,setTarget)}
                {!stopRule&&field("plan-sl","初始止损（必填）",sl,setSl)}
                {pairedLots&&<Field><FieldLabel htmlFor="plan-lots">总手数</FieldLabel>{amount("plan-lots","手数",lots,setLots,"手")}</Field>}
                {!watch&&curve&&!showTp&&<button type="button" className="entry-add-tp" disabled={busy} onClick={toggleTp}><Plus size={16}/>止盈</button>}
                {!watch&&showTp&&field("plan-tp","止盈（选填）",tp,setTp,false)}
              </div>
              <div className="entry-extras">
                {!watch&&mode!=="sma20_v1"&&!recipe&&<button type="button" disabled={busy} aria-pressed={offset} onClick={()=>editEntry(setOffset,!offset)}>
                  {offset?<CircleCheck/>:<Plus/>}ATR 偏移</button>}
                {!watch&&(!curve||showTp)&&<button type="button" disabled={busy} onClick={toggleTp}>{showTp?<Minus/>:<Plus/>}{showTp?"移除止盈":"止盈"}</button>}
                {offset&&!onClose&&!rolling&&<MobileSelect id="plan-timeframe" label="参考周期" disabled={busy} value={timeframe}
                  onChange={v=>editEntry(setTimeframe,v)} items={entryFrames.map(value=>({value,label:value}))}/>}
                {!onClose&&!offset&&!rolling&&<MobileSelect id="plan-pending-kind" label="挂单方式" disabled={busy||!side} value={pendingKind}
                  onChange={v=>editEntry(setPendingKind,v)} items={[
                    {value:"auto",label:"自动挂单"},
                    ...(side?[{value:"limit",label:pendingSide[side+"_limit"]},{value:"stop",label:pendingSide[side+"_stop"]}]:[])
                  ]}/>}
              </div>
            </>}
            {offset&&<div className="entry-offset">
              <AtrFields scope="入场" period={atrPeriod} multiple={multiplier} disabled={busy}
                onPeriod={flexible?v=>editEntry(setAtrPeriod,v):undefined}
                onMultiple={v=>editEntry(setMultiplier,v)}/>
              {!flexible&&atrPeriod!=="14"&&<Button type="button" variant="outline" disabled={busy}
                onClick={()=>editEntry(setAtrPeriod,"14")}>使用 ATR14</Button>}
              <div className="entry-calculation">
                <div><span>{onClose?"确认门槛":"预计挂单价"}</span>
                  <strong>{side?displayLevel(preview.entry):"—"}</strong></div>
                {preview.atr?<small>
                  {timeframe} · {preview.atrSource}{atrPeriod} {displayLevel(preview.atr)}
                  {mode==="trend"&&<> · 每根收盘重算，{direction==="above"?"线上加":"线下减"} {multiplier} × ATR{atrPeriod}</>}
                  {!curve&&side&&preview.entry>0&&<> · {preview.entry>+target?"上移":"下移"} {displayLevel(Math.abs(preview.entry-Number(target)))}</>}
                  {preview.reference&&<time>参考柱收盘 {displayTime(preview.reference,true)}</time>}
                </small>:<small>{offsetData?.message||"等待已确认 ATR，仍可保存草稿"}</small>}
              </div>
            </div>}
            {mode==="pending"&&!onClose&&!offset&&side&&+target>0&&pendingKind==="auto"&&!derived&&
              <div className="entry-reference" role="status">
                {referenceQuote?"目标价与参考价重合":"暂无可核验的参考报价"}，可存草稿或指定挂单方式
                <div className="entry-extras">{(["stop","limit"] as const).map(kind=>
                  <button type="button" key={kind} onClick={()=>editEntry(setPendingKind,kind)} disabled={busy}>
                    {pendingSide[side+"_"+kind]}</button>)}</div>
              </div>}
            {!watch&&(stopEnabled||stopRule)&&<>
              <ToggleGroup className="entry-segment" aria-label="初始止损方式" disabled={busy}
                value={[stopRule?"candle":legacy?"legacy":"fixed"]} onValueChange={v=>{if(v.length)setStop(v[0]==="candle"?customStop??defaultStop(timeframe,capture||onClose?1:0):undefined)}}>
                <ToggleGroupItem value="fixed">指定止损价</ToggleGroupItem>
                <ToggleGroupItem value="candle">K 线止损</ToggleGroupItem>
              </ToggleGroup>
              {comparing&&<small>同一入场参考价试算 · 原捕捉参考柱 {timeframe} ± 0.3 ATR14
                {" · 止损 "+(previousRoot?.sl??"—")+" · "+(previousRoot?.budget?.lots??"—")+" 手"}
                <br/>独立止损 · {stopText(stopRule,side==="buy")} · {root?.sl??"—"} · {root?.budget?.lots??"—"} 手
                <br/>仅以当前样本对比，实际触发时重算。</small>}
              {legacy&&<small>沿用原捕捉参考柱</small>}
              {capture&&!legacy&&!stopRule&&field("plan-sl","初始止损（必填）",sl,setSl)}
              {stopRule&&<>
                <CandleStopFields value={stopRule} frames={[...entryFrames]} disabled={busy} change={setStop}/>
                <div className="entry-calculation" data-stop="">
                  <div><span>预计止损价</span><strong>{displayLevel(+effectiveSL)}</strong></div>
                  {side&&<small>{stopRule.timeframe} · {shiftName(stopRule.shift)}{side==="buy"?"低点":"高点"} {side==="buy"?root?.low:root?.high}
                    {+stopRule.atr_multiple>0&&<> <span className="entry-buffer">{side==="buy"?"−":"+"} {stopRule.atr_multiple} × ATR{stopRule.atr_period}</span></>}
                    {stopRule.minimum_distance&&<span className="entry-minimum">最小距离 {stopRule.minimum_distance}</span>}
                  </small>}
                  <small>{root?.start&&root.end?<>{root.historical&&<>历史试算 · 开市后重算<br/></>}
                    {displayLocalTime(root.start)} – {displayTime(root.end,true)}</>:root?.message??"等待参考 K 线，仍可保存草稿"}</small>
                  {timeframe!==stopRule.timeframe&&<Button type="button" variant="ghost" onClick={()=>setShowRoot(!showRoot)}>{separate?"返回入场周期":"看止损周期"}</Button>}
                </div>
              </>}
            </>}
            {reference&&<small className="entry-reference">{reference.source==="close"?"自建 M1 收盘价":"MT4 休市参考"} {reference.close??(side==="buy"?reference.ask:reference.bid)} · {displayTime(reference.at,true)}</small>}
            <div className="trading-field-pair entry-budget">
              {!pairedLots&&<Field>
                {watch?<FieldLabel htmlFor="plan-lots">总手数</FieldLabel>:<MobileSelect id="plan-sizing" label="手数方式" disabled={busy||!!recipe}
                  value={budget?"risk":"fixed"} onChange={v=>editEntry(setBudget,v==="risk")}
                  items={[{value:"risk",label:"允许亏损"},{value:"fixed",label:"固定手数"}]}/>}
                {budget?amount("plan-loss","允许亏损 USD",loss,setLoss,"USD"):amount("plan-lots","手数",lots,setLots,"手")}
              </Field>}
              <Field>
                <FieldLabel htmlFor={budget?"plan-lots":"plan-loss"}>{budget?"手数上限":"允许亏损"}</FieldLabel>
                {budget?amount("plan-lots","手数上限",lots,setLots,"手"):amount("plan-loss","允许亏损 USD",loss,setLoss,"USD")}
              </Field>
              {pairedLots&&field("plan-risk","账户累计风险上限 USD",risk,setRisk)}
            </div>
            {watch&&!pairedLots&&field("plan-risk", "账户累计风险上限 USD", risk, setRisk)}
            {touchMode&&<OrderParts value={parts} change={v=>editEntry(setParts,v)} disabled={busy}
              total={budget?preview.estimate?.lots:lots} rule={instrument}/>}
            <div className="entry-metrics">
              <span>预计手数<strong>{preview.estimate?.lots?preview.estimate.lots+" 手":"—"}</strong></span>
              <span>止损距离<strong>{preview.estimate?.gap??"—"}</strong></span>
              <span>预计风险<strong>{preview.estimate?.risk?preview.estimate.risk+" USD":"—"}</strong></span>
            </div>
            <div className="entry-explanation" aria-live="polite" data-warning={preview.estimate?.error?true:undefined}>
              <Zap size={16}/><span>{preview.estimate?.error||explanation}
              {preview.estimate?.reward&&" · 止盈 "+preview.estimate.reward}</span>
            </div>
          </div>
          {rolling&&root?.budget?.limiting_factor==="account"&&<small className="entry-reference">
            账户剩余 {Number(root.budget.available).toFixed(2)} USD，最多 {Number(root.budget.lots)} 手</small>}
          {preview.estimate?.indicative && <small className="entry-reference">按单笔预算试算{preview.estimate.stamp ? " · 参考 "+displayTime(preview.estimate.stamp,true) : ""} · 执行前复核</small>}
          {rolling&&!watch&&<TradingDisclosure title="错过入场与失效" meta={missed==="wait"?"等待重新满足":missed==="end"?"错过即结束":"有限追入"}>
            {!touchMode&&<MobileSelect label="错过入场" disabled={busy} value={missed}
              onChange={v=>editEntry(setMissed,v as typeof missed)}
              items={[{value:"wait",label:"等待重新满足"},{value:"end",label:"错过即结束"},
                ...(pendingKind==="limit"||!canChase?[]:[{value:"chase",label:"允许有限追入"}])]}/>}
            {!touchMode&&pendingKind!=="limit"&&!canChase&&<p role="status">有限追入不可用 · {capability?.chase_reason || "请核对当前连接及品种能力"}</p>}
            {!touchMode&&missed==="chase"&&<div className="trading-field-pair">
              {field("trend-max-r","最大追入（R）",maxR,setMaxR)}
              {field("trend-window","追入窗口（分钟）",windowMinutes,setWindowMinutes)}
            </div>}
            {field("trend-invalid","失效价（可选）",invalidPrice,setInvalidPrice,false)}
            {invalidPrice&&<div className="trading-field-pair">
              <MobileSelect label="失效方向" disabled={busy} value={invalidDirection}
                onChange={v=>editEntry(setInvalidDirection,v as typeof invalidDirection)}
                items={[{value:"above",label:"达到或高于"},{value:"below",label:"达到或低于"}]}/>
              <MobileSelect label="失效确认" disabled={busy} value={invalidFrame}
                onChange={v=>editEntry(setInvalidFrame,v as typeof invalidFrame)}
                items={[{value:"touch",label:"盘中触价"},...["H1","H4","D1"].map(value=>({value,label:value+" 收盘"}))]}/>
            </div>}
          </TradingDisclosure>}
          {touchMode?<p className="more-description">{watch&&"换柱后重算目标，撤换期间可能错过成交。断线时原挂单仍可能成交。"}长期有效（GTC） · 成交后管理至全部平仓。部分成交后余单仍可能成交，不补单。</p>:<TradingDisclosure title="有效期" meta={durationText}>
          <div className="trading-field-pair">
            <Field><FieldLabel htmlFor="plan-hours">入场有效期</FieldLabel><MobileSelect id="plan-hours" disabled={busy} label="挂单有效小时"
              value={hours} onChange={v => { deadlines.current.entry = undefined; editEntry(setHours, v); }} items={[...(deadlines.current.entry ? [{value:"saved", label:displayTime(deadlines.current.entry)}] : []), ...hoursOptions.map(v => ({ value: v, label: Number(v)>=24?Number(v)/24+" 天":v+" 小时" }))]} /></Field>
            <Field><FieldLabel htmlFor="plan-days">{days==="saved"?"管理截止":"入场截止后管理"}</FieldLabel><MobileSelect id="plan-days" placeholder="请重新选择" disabled={busy} label="管理有效天数"
              value={days} onChange={v => { deadlines.current.management = undefined; edit(setDays, v); }} items={[...(deadlines.current.management ? [{value:"saved", label:displayTime(deadlines.current.management)}] : []), ...dayOptions.map(v => ({ value: v, label: v + " 天" })),...(continuousAvailable || days==="until_flat"?[{value:"until_flat",label:"至全部平仓"}]:[])]} /></Field>
          </div>
          </TradingDisclosure>}
          <TradingDisclosure title="执行限制" meta={watch?"提交点差 · 成交偏离":!touchMode&&(capture||onClose)?"追入 "+chase+" ATR · 点差等":"提交点差 · 风险上限"}>
            {stopRule&&<div className="trading-field-pair">
              {field("plan-min-stop","最小止损距离（可选）",pipInput??stopRule.minimum_distance??"",v=>{
                if(pipInput!==undefined){
                  if(!new RegExp("^(?:[0-9]{1,18}(?:[.][0-9]{0,"+(10-pipPlaces)+"})?)?$").test(v))return;
                  setPipInput(v);
                  v=shiftDecimal(v,-pipPlaces);
                }
                setStop({...stopRule,minimum_distance:v||undefined});
              },false)}
              {!!pipPlaces&&<Field><FieldLabel>止损距离单位</FieldLabel>
                <MobileSelect label="止损距离单位" disabled={busy} items={[{label:"价差",value:"price"},{label:"pip",value:"pip"}]}
                  value={pipInput===undefined?"price":"pip"} onChange={unit=>setPipInput(unit==="pip"?shiftDecimal(stopRule.minimum_distance??"",pipPlaces):undefined)}/>
              </Field>}
            </div>}
            {!touchMode&&(capture||onClose)&&field("plan-chase","最大追入距离（ATR 倍数）",chase,setChase)}
            {account.identity.currency === "CHF" && symbol !== "BTCUSD" && <p className="more-description">风险上限以 USD 填写，按券商 USDCHF Bid 换算。</p>}
            {!watch&&<div className="trading-field-pair">
              {field("plan-risk", "账户累计风险上限 USD", risk, setRisk)}
            </div>}
            <div className="trading-field-pair">
              {field("plan-spread", capture||onClose?"最大点差":"最大提交点差", spread, setSpread)}
              {(watch||capture||onClose||!!scale||rules.length>0)&&field("plan-deviation", "最大成交偏离", deviation, setDeviation)}
            </div>
            <small className="entry-reference">{["EURUSD","USDCAD"].includes(symbol) ?
              "点差 "+Number((Number(spread)*10000).toFixed(2))+" pip"+(!touchMode&&(capture||onClose)?" · 市价偏离 "+Number((Number(deviation)*10000).toFixed(2))+" pip":"")+" · 输入价格差" : "按品种价格差填写"}
              {!capture&&!onClose&&(opening?.status==="closed"&&!opening.reason?" · 审阅时选择开市策略":opening?.status==="closed"?" · 休市，按原价挂单，越价需核对":" · 挂单越价不自动转市价")}
              {offset&&!onClose&&" · 自建与券商报价差不得超过 "+deviation}</small>
          </TradingDisclosure>
          {!watch&&entryEnabled && <Button type="button" variant="plain" className="entry-remove" disabled={busy||capture&&protectFill} onClick={() => {
            setEntryEnabled(false);
            setRecipe(undefined);
            setOpenModule(undefined);
            touch();
          }}>移除入场</Button>}
        </PlanModule>
        {watch?<><PlanModule name="protection" badge="可选" summary={guard?(side==="buy"?"Bid ≥ ":"Ask ≤ ")+(guard.value||"待填")+" 时保本":"仅初始止损 · 不自动移动"}
          open={openModule==="protection"} onToggle={moduleToggle("protection")} disabled={busy}>
          <button type="button" className="watch-toggle" role="switch" aria-checked={!!guard} disabled={busy||!side}
            onClick={()=>editRules(guard?[]:[{action:"be",value:"",unit:side==="buy"?"above":"below",percent:"",afterEntry:true}])}>
            到价移至保本<i/></button>
          {guard&&field("watch-be","保本触发价",guard.value??"",value=>editRules([{...guard,value}]))}
          <small>{guard?"按各票实际开仓价移动一次，不放宽已有止损。费用与滑点另计。":"每票挂单均附初始止损。可在成交后再添加保本。"}</small>
        </PlanModule>
        <PlanModule name="add" unavailable disabled open={false} onToggle={()=>{}}>{null}</PlanModule>
        <PlanModule name="exit" badge="可选" summary={showTp?"固定止盈 "+(tp||"待填")+" · 每票全部余仓":"未设止盈"}
          open={openModule==="exit"} onToggle={moduleToggle("exit")} disabled={busy}>
          <button type="button" className="watch-toggle" role="switch" aria-checked={showTp} disabled={busy}
            onClick={()=>{toggleTp();touch();}}>固定止盈<i/></button>
          {showTp&&field("plan-tp","券商止盈价",tp,setTp)}
          <small>{showTp?"挂单附带止盈，到价平掉本票全部余仓。":"可保留止损并手动平仓，或设置固定券商止盈。"}</small>
        </PlanModule></>:<>
        <PlanRuleModule name="protection" rules={rules} change={editRules}
          context={{touchEntry:touchMode&&entryEnabled,accountId:account.id,tick:instrument?.tick_size,online,unbound:!entryEnabled,symbol,side,indicators:account.stop_indicators?.[symbol],source:account.exit_sources?.[symbol],currency:account.identity.currency,legacyCapture:entryEnabled && capture,guardFrame:entryEnabled&&(capture||curve||onClose||offset)?timeframe:"H4",demo:account.identity.environment==="demo",inheritedGuard:entryEnabled&&capture&&protectFill?timeframe:undefined,convertGuard:()=>editEntry(setProtectFill,false)}}
          open={openModule === "protection"} onToggle={moduleToggle("protection")} disabled={busy} />
        {rules.some(r=>r.portions) && <p className="more-description">{rules.filter(r=>r.portions).length} 条条件 · 先触发的 {rules.find(r=>r.portions)?.portions} 条各平 1 份</p>}
        <PlanModule name="add" summary={scaleSummary(scale)} open={openModule === "add"} onToggle={moduleToggle("add")} disabled={busy || !!draftRules}>
          {!entryEnabled && <Button type="button" variant="outline" disabled={!online || busy} onClick={() => setManagement(true)}>
            选择原仓并设置加仓
          </Button>}
          {!side ?
            <p className="more-description">请先选择持仓方向。</p> :
            <ScaleInRules limits={{touch:touchMode,candle:account.candle_stop_v1,account:account.id,tick:instrument?.tick_size,version:instrument?.version??"",spread,deviation,loss,risk,lots}} source={signalSource} key={symbol + side + String(!!scale)} order={{ symbol, order_type: side, open_price: target, position: { initial_sl: effectiveSL } }}
              disabled={busy} valueAtStart={scale} change={editScale} />}
        </PlanModule>
        <PlanRuleModule name="exit" rules={rules} change={editRules}
          context={{touchEntry:touchMode&&entryEnabled,accountId:account.id,tick:instrument?.tick_size,online,lotStep:instrument?.lot_step,lotMin:instrument?.lot_min,entryLots:entryEnabled && !budget?lots:undefined,unbound:!entryEnabled,symbol,side,indicators:account.stop_indicators?.[symbol],source:account.exit_sources?.[symbol],currency:account.identity.currency,legacyCapture:entryEnabled && capture}}
          open={openModule === "exit"} onToggle={moduleToggle("exit")} disabled={busy} /></>}
      </div>
      {watch&&<div className="watch-policy">
        {touchMode&&<span>长期有效（GTC） · 成交后持续管理至全部平仓</span>}
        <span>{virtual?"模拟通知 · 不外发":"执行通知 · "+notificationStatus(account)}</span>
      </div>}
      {draftSaved && <p role="status" className="more-description">{needsVerification?"草稿已保存 · 行情待核验，恢复后请重新核验":"草稿已保存"}</p>}
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
    </form>
  </div>, !entryEnabled && rules.length > 0 && !scale
    ? <Button type="submit" form={formId} disabled={busy || !online || !scopeReady}>{busy ? "保存中…" : "保存计划"}</Button>
    : <>
    {watch&&<small className="watch-estimate" role="status">{watchError||((root?.budget?.fee_basis==="history"?"预计风险 · 含费 ":"费用待核实 · 预计风险 ")+Number(root?.budget?.worst_risk).toFixed(2)+" USD")}</small>}
    <Button type="button" variant="outline" disabled={busy || !online || !hasRules || !scopeReady || (draftSaved && !needsVerification)} onClick={() => submit(false)}>{needsVerification?"重新核验":"保存草稿"}</Button>
    <Button type="submit" form={formId} disabled={busy || !online || !hasRules || !scopeReady || !!watchError}>{busy ? "处理中…" : "审阅计划"}</Button>
  </>);
}
