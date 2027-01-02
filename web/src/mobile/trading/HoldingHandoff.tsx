import { useTradingEnvironment } from "./environment";
import { ReviewNotice } from "./ReviewNotice";
import { RuleChoice } from "./RuleChoice";
import TransferPicker from "./TransferPicker";
import ExitQueueReview from "./ExitQueueReview";
import { rebindRules, rebindScale } from "./recipeBinding";
import ExitReceipts from "./ExitReceipts";
import PlanTemplates from "./PlanTemplates";
import { useEffect, useId, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { CheckCircle2, Circle } from "lucide-react";
import { ApiError, errorMessage } from "../../api";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { displayTime } from "../displayTime";
import { price } from "./format";
import {ScaleSummary} from "./ScaleSummary";
import {bindScope,ScaleReview} from "./ScalePolicyEditor";
import ScaleInRules, { pendingScale, addScale, type ScaleIn } from "./ScaleInRules";
import PositionRules, { exitSteps, referencesHolding, triggerNames, type Rule } from "./PositionRules";
import { PlanModule, PlanRuleModule, scaleSummary, type PlanModuleName } from "./PlanModules";
import TradingDisclosure from "./TradingDisclosure";
import { isUnboundManagement } from "./planPresentation";
import { AccountIdentity } from "./AccountIdentity";
import { type Recipe, type Account, type AmendmentReview, type Order, type PendingAmendment, type Plan, type Spec, type Step, type TradingSession } from "./trading";

type Start = { focusAdd?:boolean; manualOnly?:boolean; join?:boolean; edit?:boolean; source?:Plan; ticket?:string; draft?:Plan };
type ManagementRules = { title:string; rules:Rule[]; hours:string; scale?:ScaleIn };
export type ManagementPlanDraft = ManagementRules & {
  module?:PlanModuleName;
  plan?:Plan;
  symbol:string;
  side:"buy"|"sell"|"";
  back(draft:ManagementRules):void;
};
type Props = { start:Start; account:Account; orders:Order[]; disabled:boolean; done(p:Plan):void;
  stateChanged(d:boolean,b:boolean):void; composer?:ManagementPlanDraft; footer?: HTMLDivElement | null;
  session?: TradingSession; attemptKey?: string };
const messages:Record<string,string> = {
  RULE_CONSUMED:"该条件已执行，请先核对持仓与原计划",
  ORIGINAL_R_UNKNOWN:"无法确定初始风险，请使用价格或指定原始止损",
  POSITION_CHANGED:"持仓已变化，请重新选择", MANAGEMENT_CONFLICT:"持仓管理权已变化",
  MANUAL_POSITION_CONFLICT:"券商持仓与原记录不符", RECONCILIATION_REQUIRED:"等待券商回执与快照一致",
  SHARED_DEPENDENCY:"请先核对原计划跨仓规则", INCOMPLETE_SCOPE:"请核对全部目标的持仓规则",
  SHARE_UNEXECUTABLE:"减仓量不符合券商手数限制", PLAN_EXPIRED:"管理期限已过",
  QUOTE_STALE:"等待券商更新报价", SPREAD_LIMIT:"当前点差超过执行上限",
  RISK_LIMIT:"加仓风险超过单笔上限", ACCOUNT_RISK_LIMIT:"加仓风险超过账户上限",
  GROUP_RISK_LIMIT:"加仓风险超过交易组上限",
};
// Fallback limits for existing positions without an approved source plan.
// Protection and exit rules cannot increase exposure. Scale-ins require explicit limits.
const managementSpread: Record<string, string> = {
  EURUSD: "0.00030", USDCAD: "0.00035", XAUUSD: "1.50", BTCUSD: "75",
};
const managementBudget = "10";

function liveAlias(plan:Plan,id:string) {
  return plan.conditions?.find(c=>c.evidence.position_id===id && !c.evidence.transferred_to)?.step_id;
}

function inherit(plan:Plan, id:string, alias:string):Step[] {
  const source=plan.approved_spec;
  if (!source) throw new Error("请先核对原计划版本");
  const key=liveAlias(plan,id) ?? (source.attached ? "holding" : source.steps.find(s=>s.intent.action==="open")?.id);
  if (!key) throw new Error("无法核实原持仓引用");
  const rules=source.steps.filter(s=>s.intent.position_step===key && !s.targets?.length && !s.trigger);
  const names=new Map(rules.map(s=>[s.id,crypto.randomUUID()]));
  return rules.map(s=>{
    if (s.after && s.after!==key && !names.has(s.after)) throw new Error("请先核对跨仓依赖");
    return {...s,id:names.get(s.id)!,after:s.after ? names.get(s.after) : undefined,
      module:s.intent.action==="modify"?"protection":"exit",intent:{...s.intent,position_step:alias}};
  });
}

function managedLimits(plan: Plan | undefined, order: Order) {
  const alias = plan && order.position && liveAlias(plan, order.position.position_id);
  const steps = plan?.approved_spec?.steps.filter(s => s.intent.symbol === order.symbol) ?? [];
  const entry = steps.find(s => s.id === alias && s.intent.action === "open") ??
    steps.find(s => s.intent.action === "open" && s.module !== "add" && s.intent.order_type?.startsWith(order.order_type));
  const guard = steps.find(s => alias && s.intent.position_step === alias);
  const intent = guard?.intent ?? entry?.intent;
  const fallback = managementSpread[order.symbol];
  return {max_spread: intent?.max_spread ?? fallback, max_deviation: intent?.max_deviation ?? fallback,
    max_loss_usd: intent?.max_loss_usd ?? managementBudget};
}

export default function HoldingHandoff({account,orders,start,disabled,done,stateChanged,composer,footer,session,attemptKey}:Props) {
  const { trading, now: businessNow } = useTradingEnvironment();
  const formId = useId();
  const [pool]=useState(()=>orders.filter(o=>o.status==="position"));
  const sourceId=!composer && !start.edit && !start.join && !start.draft ?
    start.source?.id ?? pool.find(o=>o.ticket===start.ticket)?.position?.manager_plan_id : undefined;
  const picker=!!sourceId || !!start.manualOnly;
  const transferOptions=useRef<HTMLDetailsElement>(null);
  useEffect(()=>{
    if(!start.focusAdd || !transferOptions.current)return;
    const options=transferOptions.current;
    options.open=true;
    const frame=requestAnimationFrame(()=>options.querySelector(".scale-in-editor")?.scrollIntoView({block:"center"}));
    return ()=>cancelAnimationFrame(frame);
  },[start.focusAdd]);
  const [manualScope,setManualScope]=useState("");
  const scopeOf=(o:Order)=>o.symbol+" "+(o.order_type==="buy"?"多":"空");
  const scopes=start.manualOnly ? [...new Set(pool.filter(o=>!o.position?.manager_plan_id).map(scopeOf))] : [];
  const activeScope=manualScope || scopes[0];
  const [selected,setSelected]=useState(()=>pool.filter(o=>sourceId ?
    o.position?.manager_plan_id===sourceId && (!start.ticket || o.ticket===start.ticket) && Number(o.sl)>0 :
    start.ticket ? o.ticket===start.ticket : !start.join && !!start.source && o.position?.manager_plan_id===start.source.id));
  const [target,setTarget]=useState(start.join || start.edit ? start.source?.id ?? "" : "");
  const pending=start.join?start.source?.spec.pending_scale:undefined;
  const [scale,setScale]=useState<ScaleIn | undefined>(composer?.scale??(pending?pendingScale(start.source?.spec):undefined));
  const [replacePortions,setReplacePortions]=useState(false);
  const [combine,setCombine]=useState(false);
  const [untilFlat,setUntilFlat]=useState((!start.join && (!start.source || start.source.state==="expired") && account.identity.environment==="demo" && account.until_flat_available===true) || start.source?.approved_spec?.management_end==="until_flat" || start.source?.spec.management_end==="until_flat");
  const [hours,setHours]=useState(composer?.hours ?? "720");
  const [title,setTitle]=useState(composer?.title ?? "");
  const [recipe,setRecipe]=useState<Recipe>();
  const [scaleTarget,setScaleTarget]=useState<string>();
  const [scaleVersion,setScaleVersion]=useState(0);
  const [rules,setRules]=useState<Rule[]>(composer?.rules ?? []);
  const [openModule,setOpenModule]=useState<PlanModuleName | undefined>(composer?.module);
  const [sl,setSL]=useState<Record<string,string>>({});
  const [budget,setBudget]=useState(pending?start.source?.spec.max_account_risk_usd??"":"");
  const [spread,setSpread]=useState(pending?.intent.max_spread??""), [deviation,setDeviation]=useState(pending?.intent.max_deviation??""), [loss,setLoss]=useState(pending?.intent.max_loss_usd??"");
  const [draft,setDraft]=useState(start.draft);
  const [review,setReview]=useState<AmendmentReview>();
  const [recovering,setRecovering]=useState(!!attemptKey);
  const [uncertain,setUncertain]=useState(false);
  const [acknowledged,setAcknowledged]=useState(false);
  const resets=review?.steps.some(s=>s.targets?.some(t=>t.reset));
  const needsConfirmation=resets || Object.values(review?.holdings??{}).some(h=>h.prior.some(p=>p.state==="removed"));
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  const [conflict,setConflict]=useState(false);
  const request=useRef<unknown>(undefined);
  const keys=useRef<{save: string; apply: string}>({save:crypto.randomUUID(),apply:crypto.randomUUID()});
  const originalAttempt=useRef<PendingAmendment | undefined>(undefined);
  useEffect(() => {
    if (!attemptKey || !session) return;
    let active = true;
    void session.recoverAmendment(attemptKey).then(attempt => {
      if (!active || !attempt) return;
      originalAttempt.current = attempt;
      keys.current.apply = attempt.key;
      setDraft(attempt.draft);
      setReview(attempt.review);
      setAcknowledged(true);
      setUncertain(true);
    }).catch(() => {}).finally(() => { if (active) setRecovering(false); });
    return () => { active = false; };
  }, [attemptKey, session]);
  const blocked=busy||disabled||recovering;
  const host = (start.edit || start.join) && start.source?.id === target ? start.source : account.plans.find(p => p.id === target);
  const inheritedGroups:Rule[] = (host?.approved_spec?.steps??[]).flatMap(s=>{
    const c=s.condition,i=s.intent;
    if(!s.exit_scope || !c || !s.exit_window_seconds || i.action!=="close")return [];
    return [{group:true,group_key:s.id,unit:c.managed_exit?undefined:c.source==="mt4_r_v1"?"r":c.kind==="at_or_below"?"below":"above",
      value:s.exit_offset?.base??c.threshold,managed_exit:c.managed_exit,managed_kind:c.managed_exit?c.kind:undefined,
      action:s.portions?"portion":i.close_remaining?"all":i.original_fraction==="1/3"?"third":i.original_fraction?"part":"fixed",
      percent:i.original_fraction?String(Number(i.original_fraction)*100):"",portions:s.portions,
      exit_window_seconds:s.exit_window_seconds,exit_offset:s.exit_offset}];
  });
  const savedRules=start.edit ? undefined : host?.spec.management_rules ??
    (host && inheritedGroups.length?{rules:inheritedGroups,hours:0,symbol:undefined,side:undefined}:undefined);
  const first=selected[0];
  const scaleOrder=scaleTarget ? selected.find(o=>o.ticket===scaleTarget) : first;
  const scopeSymbol=pending?.intent.symbol||savedRules?.symbol || composer?.symbol || (start.join ? start.source?.managed_positions?.length && pool.find(o => o.position?.manager_plan_id === start.source?.id)?.symbol || undefined : undefined);
  const scopeSide=pending?.intent.order_type||savedRules?.side || composer?.side || (start.join ? pool.find(o => o.position?.manager_plan_id === start.source?.id)?.order_type : undefined);
  const inScope=(o:Order)=>(!scopeSymbol || o.symbol===scopeSymbol) && (!scopeSide || o.order_type===scopeSide);
  const visibleOrders=start.edit ? pool.filter(order => order.position?.manager_plan_id === start.source?.id) : (start.join || composer) ? pool.filter(inScope) : pool;
  const compatible=(o:Order)=>inScope(o) && (!start.manualOnly || scopeOf(o)===activeScope) && (!first || (o.symbol===first.symbol && o.order_type===first.order_type));
  const renewing=!!start.source && target===start.source.id;
  const candidates = start.source ? [...account.plans.filter(p => p.id !== start.source?.id), start.source] : account.plans;
  const eligible=candidates.filter(p=>{
    const management=p.spec.management_rules;
    if (start.edit && p.id !== start.source?.id) return false;
    if (isUnboundManagement(p) && start.manualOnly && !first) {
      const sym=management?.symbol??p.spec.pending_scale?.intent.symbol;
      const direction=management?.side??p.spec.pending_scale?.intent.order_type;
      return !!direction && sym+" "+(direction==="buy"?"多":"空")===activeScope;
    }
    if (isUnboundManagement(p))
      return !first || first.symbol===(management?.symbol??p.spec.pending_scale?.intent.symbol) && first.order_type===(management?.side??p.spec.pending_scale?.intent.order_type);
    return (p.version===p.approved_version || !!p.workflow && !p.workflow.candidate_version) &&
      (["active","paused_entries"].includes(p.state) || !!start.edit && ["expired","stopped"].includes(p.state)) &&
      (p.spec.external || p.spec.positions || start.edit && p.managed_positions?.length) && (p.id===start.source?.id || !selected.some(o=>o.position?.manager_plan_id===p.id)) &&
      pool.some(o=>o.position?.manager_plan_id===p.id && compatible(o));
  });
  const [bindings,setBindings]=useState<Record<string,Partial<Rule> & {skip?:boolean}>>({});
  const savedGroups=(savedRules?.rules ?? []).filter(rule=>rule.group_key).map(rule=>{
    const key=rule.group_key!;
    const previous=host?.approved_spec?.steps.find(step=>step.id===key);
    const existing=pool.filter(order=>order.position?.manager_plan_id===host?.id && order.position &&
      previous?.targets?.includes(liveAlias(host!,order.position.position_id)??""));
    const members=[...new Set([...existing,...selected])];
    const options=bindings[key]??{};
    const priorReference=existing.find(o=>o.position && host && liveAlias(host,o.position.position_id)===previous?.trigger);
    const defaults=existing.length>1 && priorReference?{triggerTicket:priorReference.ticket}:{};
    const configure=(patch:typeof options)=>{
      touch();
      setBindings({...bindings,[key]:{...options,...patch}});
    };
    return {key,previous,existing,members,rule:{...rule,...defaults,...options},configure};
  });
  const newRules=(savedRules?.rules ?? rules).flatMap(rule=>{
    const saved=savedGroups.find(item=>item.key===rule.group_key);
    if(saved) return saved.rule.skip ? [] : [saved.rule];
    return [rule.portions && selected.length>1 && !rule.group?{...rule,group:true}:rule];
  });
  const needsRisk=(rule:Rule)=>rule.managed_kind==="drawdown_r" || rule.unit==="r" || rule.action==="trail" || rule.managed_exit?.below_r!=null;
  const ruleContext={accountId:account.id,tick:account.snapshot?.instruments?.find(x=>x.symbol===first?.symbol)?.tick_size,
    demo:account.identity.environment==="demo",guardFrame:"H4",symbol:first?.symbol,side:first?.order_type,currency:account.identity.currency,
    indicators:first ? account.stop_indicators?.[first.symbol]:undefined,
    source:first ? account.exit_sources?.[first.symbol] : undefined,
    lotStep:account.snapshot?.instruments?.find(x=>x.symbol===first?.symbol)?.lot_step,
    lotMin:account.snapshot?.instruments?.find(x=>x.symbol===first?.symbol)?.lot_min,
    targets:selected.map(order=>({value:order.ticket,lots:order.lots,open:order.open_price,label:`#${order.ticket} · ${price(order.lots)} 手`}))};
  const manual=selected.filter(o=>!o.position?.position_id);
  const label=(id:string|null)=>id ? account.plans.find(p=>p.id===id)?.spec.title || "原计划" : "手工持仓";
  const touch=()=>{request.current=undefined;keys.current.save=crypto.randomUUID();setError("");stateChanged(true,false);};
  const moduleToggle=(name:PlanModuleName)=>(open:boolean)=>setOpenModule(open ? name : undefined);
  const updateRules=(value:Rule[])=>{
    touch();
    if(value.length!==rules.length || value.some((rule,i)=>rule.action!==rules[i].action || rule.unit!==rules[i].unit ||
      rule.targetTicket!==rules[i].targetTicket)) setRecipe(undefined);
    setRules(value);
  };
  async function build(){
    if (!first || (target && !eligible.some(p=>p.id===target))) throw new Error("请重新选择持仓和目标计划");
    const contract=account.snapshot.instruments?.find(i=>i.symbol===first.symbol);
    if(!contract || !managementSpread[first.symbol]) throw new Error("缺少可托管的交易合约");
    const spec:Spec={schema_version:2,title:title.trim() || first.symbol+" 持仓管理",
      expires_at:businessNow()+Math.round(Number(hours)*3600000),max_account_risk_usd:scale ? budget : "",steps:[],
      ...host?.approved_spec,external:{},positions:{},takeover:{}};
    if (savedRules && host?.spec.management_rules) {
      spec.management_rules=host.spec.management_rules;
      if (host && isUnboundManagement(host)) {
        spec.title=host.spec.title;
        spec.expires_at=businessNow()+savedRules.hours*3600000;
        spec.max_account_risk_usd=host.spec.max_account_risk_usd;
      }
    }
    if(untilFlat){
      spec.management_end="until_flat";
      spec.expires_at=null;
    } else if(spec.management_end==="until_flat" || (start.edit && host?.state==="expired")){
      spec.management_end="fixed";
      spec.expires_at=businessNow()+Math.round(Number(hours)*3600000);
    }
    spec.steps = [...spec.steps];
    // Only the new external bindings in this draft may share a new group.
    delete spec.group_external;
    delete spec.pending_scale;
    if(combine && manual.length>1) spec.group_external=true;
    if (scale && (selected.length>1 && !scaleTarget || !scaleOrder || !scale.policy && !scaleOrder.position?.manager_plan_id))
      throw new Error("请单独选择一笔已托管的原仓");
    if (scale && [spread, deviation, loss, spec.max_account_risk_usd].some(field => !(Number(field) > 0)))
      throw new Error("最大点差、最大偏差和风险上限须大于 0");
    if (scale && !scale.policy && [...(scale.unit==="trend"?[]:[scale.threshold]), scale.lots, scale.stop, scale.limit, scale.deadline].some(value => !(Number(value) > 0)))
      throw new Error("请补齐加仓触发值、手数、止损、组风险上限和期限");
    if(host && !isUnboundManagement(host)){
      const existing=pool.filter(o=>o.position?.manager_plan_id===host.id);
      for(const o of existing){
        const id=o.position!.position_id;
        const alias=liveAlias(host,id);
        if(!alias) throw new Error("目标计划持仓已变化，请刷新");
        spec.positions![alias]=id;
      }
      if(!host.approved_spec || !existing.length) throw new Error("无法核实目标计划，请刷新持仓");
      const aliases=new Set(Object.keys(spec.positions!));
      if (start.edit) {
        if (replacePortions) {
          if (!newRules.some(rule=>rule.action==="portion"))
            throw new Error("请添加新的平 1 份规则，再审阅余仓分配");
          const removed = new Set(spec.steps.filter(s=>s.portions).map(s=>s.id));
          spec.steps = spec.steps.filter(s=>!removed.has(s.id));
          if (spec.template_source?.instances?.some(group=>group.some(id=>removed.has(id)))) delete spec.template_source;
          if (spec.management_rules) {
            const keep=spec.management_rules.rules.filter(rule=>rule.action!=="portion");
            if (keep.length) spec.management_rules={...spec.management_rules,rules:keep};
            else delete spec.management_rules;
          }
        }
        const opening = spec.steps.filter(step => step.module === "entry" && step.intent.action === "open");
        if (opening.length && opening.every(step => aliases.has(step.id))) {
          const openingIds = new Set(opening.map(step => step.id));
          spec.steps = spec.steps.filter(step => !openingIds.has(step.id)).map(step =>
            step.after && openingIds.has(step.after) ? {...step, after: undefined} : step);
          delete spec.split_entry;
          delete spec.entry_deadline;
          if (spec.template_source?.instances?.some(group => group.some(id => openingIds.has(id)))) delete spec.template_source;
        }
      }
      if (savedRules) spec.steps=spec.steps.filter(s=>s.intent.position_step && aliases.has(s.intent.position_step));
      for(const s of spec.steps){
        const ref=s.trigger??s.intent.position_step;
        if(!ref || !aliases.has(ref) || (s.module==="add" && aliases.has(s.id)))
          throw new Error("原版本包含尚未结算的入场、已执行的加仓或无法核实的持仓。当前规则继续生效。");
      }
      if(scale && spec.steps.some(s=>s.module==="add"||s.targets?.length))
        throw new Error("目标计划已有加仓或整组规则，请勿重复设置");
    }
    const templateAddOnly=!!recipe && !recipe.body.steps.some(s=>s.module==="entry") &&
      recipe.body.steps.some(s=>s.module==="add");
    const templateCross=!!recipe && !templateAddOnly && !recipe.body.steps.some(s=>s.module==="entry") &&
      (rules.some(r=>r.group) || recipe.body.slots.length>1 || new Set(rules.map(r=>r.targetTicket).filter(Boolean)).size>1);
    const instances:string[][]=[];
    if(recipe) spec.template_source={template_id:recipe.template_id,version:recipe.version,instances};
    const sources=new Map<string,Plan>();
    const aliasByTicket=new Map<string,string>();
    const limitsByTicket=new Map<string,{max_spread:string;max_deviation:string;max_loss_usd:string}>();
    if (host) {
      for (const order of pool) {
        if (order.position?.manager_plan_id!==host.id) continue;
        const alias=liveAlias(host,order.position.position_id);
        if(alias) aliasByTicket.set(order.ticket,alias);
        limitsByTicket.set(order.ticket,managedLimits(host,order));
      }
    }
    for(const order of selected){
      const pos=order.position;
      const current=host && pos?.manager_plan_id===host.id ? liveAlias(host,pos.position_id):undefined;
      const alias=current??crypto.randomUUID();
      aliasByTicket.set(order.ticket,alias);
      let source = host;
      if(current){
        if(!spec.positions![current])throw new Error("请核对原计划的持仓范围");
      } else if(pos?.manager_plan_id){
        const id=pos.manager_plan_id;
        source=sources.get(id) ?? await trading.plan(account.id,id);
        sources.set(id,source);
        if(!pos.generation || !source.approved_version || pos.managed_version!==source.approved_version)
          throw new Error("管理版本已更新，请重新选择");
        spec.positions![alias]=pos.position_id;
        spec.takeover![alias]={plan_id:id,version:source.approved_version,generation:pos.generation};
        if (!savedRules) spec.steps.push(...inherit(source,pos.position_id,alias));
      } else if(pos?.position_id) {
        spec.positions![alias]=pos.position_id;
        source=account.plans.find(p=>p.id===pos.source_plan_id);
      } else {
        const original_sl=sl[order.ticket]?.trim()||undefined;
        spec.external![alias]={ticket:order.ticket,symbol:order.symbol,expected_order_hash:order.expected_order_hash,
          lots_basis:"adoption",risk_basis:original_sl?"specified":newRules.some(needsRisk)?"adoption":"unknown", original_sl};
      }
      const inheritedBudget = source?.approved_spec?.max_account_risk_usd;
      if(!host && !scale && inheritedBudget &&
        (!spec.max_account_risk_usd || Number(inheritedBudget)<Number(spec.max_account_risk_usd)))
        spec.max_account_risk_usd=inheritedBudget;
      const limits = scale ? {max_loss_usd:loss,max_spread:spread,max_deviation:deviation} : managedLimits(source,order);
      limitsByTicket.set(order.ticket,limits);
      const orderRules=(current && savedRules ? [] : newRules).filter(r=>!r.group && (!r.targetTicket || r.targetTicket===order.ticket));
      const chosen=templateCross ? [] : exitSteps(orderRules,{symbol:order.symbol,rule_version:contract.version,
        ...limits},alias);
      const ids=chosen.map(()=>crypto.randomUUID());
      if(recipe && !templateAddOnly && !templateCross) instances.push(ids);
      chosen.forEach((s,i)=>spec.steps.push({...s,id:ids[i],module:s.intent.action==="modify"?"protection":"exit"}));
      if(scale && order===scaleOrder){
        const scaleIds=addScale(spec,alias,order,scale,contract.version,spread,deviation,loss);
        if(recipe && templateAddOnly) instances.push(scaleIds);
      }
      if(!newRules.some(r=>r.group) && !templateCross && !spec.steps.some(s=>s.intent.position_step===alias||s.trigger===alias))
        throw new Error("请为 #"+order.ticket+" 添加管理规则");
    }
    for (const step of spec.steps) {
      if (step.module !== "exit" || step.targets?.length || step.retain_broker_tp) continue;
      const clearing = spec.steps.find(s=>s.intent.action==="modify" && s.intent.tp==="0" &&
        s.intent.position_step===step.intent.position_step);
      if (clearing && !step.after) step.after = clearing.id;
    }
    // Immediate approved clears precede the rules gated by their broker confirmation.
    spec.steps = [...spec.steps.filter(s=>s.intent.action==="modify" && s.intent.tp==="0" && !s.after),
      ...spec.steps.filter(s=>!(s.intent.action==="modify" && s.intent.tp==="0" && !s.after))];
    const groupIds=new Map<Rule,string>();
    for (const rule of newRules.filter(rule=>rule.group)) {
      const saved=savedGroups.find(item=>item.key===rule.group_key);
      const members = saved?.members ?? selected.filter(order=>!rule.groupTickets || rule.groupTickets.includes(order.ticket));
      if (!members.length) throw new Error("请选择退出的持仓");
      if (saved?.previous && saved.previous.targets?.length!==saved.existing.length)
        throw new Error("原规则持仓已变化，请先核对余仓");
      if (members.length>1 && referencesHolding(rule) && !rule.triggerTicket)
        throw new Error("请明确选择参考持仓");
      const ticket = rule.triggerTicket ?? members[0].ticket;
      const alias = aliasByTicket.get(ticket);
      if (!alias || !members.some(order=>order.ticket===ticket)) throw new Error("请重新选择触发依据");
      const [step] = exitSteps([rule], {symbol:first.symbol,rule_version:contract.version,...limitsByTicket.get(ticket)!}, alias, true);
      const targetLots = rule.action==="fixed" ? Object.fromEntries(members.map(order=>{
        const lots = rule.targetLots?.[order.ticket] ?? saved?.previous?.target_lots?.[aliasByTicket.get(order.ticket)!] ?? rule.lots;
        if (!(Number(lots)>0)) throw new Error(`请填写 #${order.ticket} 的平仓手数`);
        return [aliasByTicket.get(order.ticket)!,lots!];
      })) : undefined;
      const next:Step={...step,id:rule.group_key ?? crypto.randomUUID(),module:"exit",trigger:alias,
        exit_scope:"selected_positions",targets:members.map(order=>aliasByTicket.get(order.ticket)!),target_lots:targetLots};
      groupIds.set(rule,next.id);
      if (saved?.previous) {
        const previous=saved.previous;
        if (previous.intent.rule_version!==contract.version) throw new Error("合约已更新，请先核对原规则");
        const index=spec.steps.findIndex(step=>step.id===previous.id);
        if(index<0) throw new Error("原规则已变化，请重新审阅");
        spec.steps[index]={...previous,trigger:alias,targets:next.targets,target_lots:targetLots,
          intent:{...previous.intent,position_step:alias}};
      } else spec.steps.push(next);
    }
    if(templateCross){
      const crossIds:string[]=[];
      for(const rule of rules){
        if(rule.group){
          const id=groupIds.get(rule);
          if(!id)throw new Error("请重新绑定模板持仓");
          crossIds.push(id);
          continue;
        }
        if(!rule.targetTicket) throw new Error("请为模板规则绑定目标持仓");
        const order=selected.find(o=>o.ticket===rule.targetTicket);
        if(!order) throw new Error("模板目标不在本次持仓范围");
        const alias=aliasByTicket.get(order.ticket)!;
        const limits=limitsByTicket.get(order.ticket)!;
        const [step]=exitSteps([rule],{symbol:order.symbol,rule_version:contract.version,...limits},alias);
        const id=crypto.randomUUID();crossIds.push(id);
        spec.steps.push({...step,id,module:step.intent.action==="modify"?"protection":"exit"});
      }
      instances.push(crossIds);
      for(const order of selected){
        const alias=aliasByTicket.get(order.ticket)!;
        if(!spec.steps.some(s=>s.intent.position_step===alias||s.trigger===alias||s.targets?.includes(alias)))
          throw new Error("请为 #"+order.ticket+" 添加管理规则");
      }
    }
    if(spec.steps.length>30) throw new Error("绑定后超过 30 个执行步骤，请减少规则或持仓");
    if(!spec.max_account_risk_usd) spec.max_account_risk_usd = managementBudget;
    const candidate=host ?? composer?.plan;
    if(scale?.policy)bindScope(spec,scale);
    return {account_id:account.id,plan_id:candidate?.id,expected_version:candidate?.version??0,idempotency_key:keys.current.save,spec};
  }
  async function submit(saveOnly = false){
    if(blocked || (needsConfirmation&&!acknowledged))return;
    setBusy(true);stateChanged(!draft,true);setError("");setConflict(false);
    let saved=draft;
    const applying=!!(review && draft);
    async function clearAttempt() {
      const attempt=originalAttempt.current;
      if (!attempt || !session) return;
      await session.rememberAmendment(JSON.stringify([account.id,attempt.draft.id]));
      if (attempt.routeKey) await session.rememberAmendment(attempt.routeKey);
      originalAttempt.current=undefined;
    }
    try{
      if(review && draft){
        const draftKey=JSON.stringify([account.id,draft.id]);
        const attempt=originalAttempt.current ?? {draft,review,key:keys.current.apply,routeKey:attemptKey!==draftKey ? attemptKey : undefined};
        originalAttempt.current=attempt;
        await session?.rememberAmendment(draftKey,attempt);
        if (attempt.routeKey) await session?.rememberAmendment(attempt.routeKey,attempt);
        const result=await trading.apply(account.id,draft,review.review_digest,keys.current.apply);
        await clearAttempt();
        done(result);return;
      }
      if(!saved){
        request.current??=await build();
        saved=await trading.save(request.current);setDraft(saved);
      }
      if(saveOnly){
        done(saved);return;
      }
      const check=await trading.review(account.id,saved.id);
      if(check.version!==saved.version || check.digest!==saved.digest || check.approved_version!==saved.approved_version)
        throw new Error("版本已更新，请重新打开计划");
      setConflict(check.issues.some(code=>["MANAGEMENT_CONFLICT","POSITION_CHANGED","MANUAL_POSITION_CONFLICT"].includes(code)));
      if(check.issues.length) throw new Error(check.issues.map(c=>messages[c]??c).join("、"));
      if(!check.holdings || !check.review_digest) throw new Error("缺少逐笔审阅结果");
      if(!!check.group_external!==!!saved.spec.group_external) throw new Error("交易组范围已变化，请重新核对");
      setReview(check);
    }catch(e){
      const unknown=applying && (!(e instanceof ApiError) || e.status>=500 || e.status===408 || !!e.retryable);
      setUncertain(unknown);
      if(applying && !unknown){
        await clearAttempt();
        setReview(undefined);setAcknowledged(false);keys.current.apply=crypto.randomUUID();
      }
      if(!unknown && e instanceof ApiError && ["MANAGEMENT_CONFLICT","POSITION_CHANGED","MANUAL_POSITION_CONFLICT","REVIEW_CHANGED"].includes(e.code)){
        setConflict(true);setReview(undefined);setAcknowledged(false);keys.current.apply=crypto.randomUUID();
      }
      setError(unknown ? "批准结果尚未确认，请核对原请求，避免重复操作。" : e instanceof ApiError ? messages[e.code] ?? errorMessage(e) : errorMessage(e));
    }
    finally{setBusy(false);stateChanged(!saved,false);}
  }
  const scaleEditor = scaleOrder &&
    (composer ? selected.length===1 || !!scaleTarget : !!scale || selected.length===1) &&
    <ScaleInRules limits={{touch:account.touch_entry_v1,candle:account.candle_stop_v1,account:account.id,tick:account.snapshot.instruments?.find(i=>i.symbol===scaleOrder.symbol)?.tick_size,version:account.snapshot.instruments?.find(i=>i.symbol===scaleOrder.symbol)?.version??"",spread,deviation,loss,risk:budget}} source={ruleContext.source} key={`${scaleOrder.ticket}:${scaleVersion}`} order={scaleOrder} disabled={blocked}
      valueAtStart={scale} change={v=>{
        touch();
        if(recipe && (!v || !scale || v.unit!==scale.unit || v.protection!==scale.protection ||
          v.sizing!==scale.sizing || v.exitMode!==scale.exitMode || !!v.closeR!==!!scale.closeR)) setRecipe(undefined);
        setScale(v);
      }}/>;
  const options = first && <>
        {!host && <div className="trading-field-pair">
          <label>计划名称<Input maxLength={120} value={title} placeholder={first.symbol+" 持仓管理"} onChange={e=>setTitle(e.target.value)}/></label>
          {!untilFlat && <label>管理时长（小时）<Input type="number" min={1} max={8760} required value={hours} onChange={e=>setHours(e.target.value)}/></label>}</div>}
        {account.identity.environment==="demo" && (account.until_flat_available || untilFlat) && (!host || start.edit || savedRules) &&
          <RuleChoice checked={untilFlat} disabled={blocked} onChange={v=>{touch();setUntilFlat(v);}}>持续管理至全部平仓</RuleChoice>}
        {host?.state==="expired" && <p role="alert">到期后自动保护已停止。续管批准后，已满足的移保本或平仓规则可能立即执行。</p>}
        {host && !untilFlat && (host.approved_spec?.management_end==="until_flat" || host.state==="expired") &&
          <label>续管小时<Input type="number" min={1} max={8760} value={hours} onChange={e=>{touch();setHours(e.target.value);}}/></label>}
        <section><strong>持仓规则</strong>
          {start.edit && host?.approved_spec?.steps.some(s=>s.portions) && <RuleChoice checked={replacePortions} disabled={blocked}
              onChange={checked=>{touch();setReplacePortions(checked);}}>按余仓重分，替换原分批条件</RuleChoice>}
          <p>{replacePortions ? "请添加新的平 1 份规则。批准后停用原分批条件，已成交记录和独立保护保留。" : start.edit ? "已有规则和管理权保留。新增规则在批准新版本后生效。" :
            "沿用逐笔保护和平仓规则。转出时请核对加仓和整组退出是否停用。券商止损保持不变。"}</p>
          {!savedRules && !rules.length && !scale && <PlanTemplates accountId={account.id} disabled={blocked}
            targets={selected.map(o=>({value:o.ticket,label:`#${o.ticket} · ${o.symbol}`}))}
            apply={(t,v,sc,binding)=>{
              touch();setRecipe(t);
              if(sc){
                setRules([]);setScale(rebindScale(sc,ruleContext.source));
                setScaleTarget(binding?.addTarget??binding?.slots?.[t.body.slots[0]]??selected[0]?.ticket);
                setScaleVersion(v=>v+1);
              }else{setRules(rebindRules(v,ruleContext.source));setScale(undefined);setScaleTarget(undefined);}
            }}/>}
          {recipe && <p>{recipe.name} · v{recipe.version} · 按本次持仓重新计算</p>}
          {savedRules ? <>
            {savedGroups.map(({rule,key,members,existing,previous,configure})=><div key={key}>
              <RuleChoice checked={!rule.skip} disabled={blocked}
                onChange={checked=>configure({skip:!checked})}>{rule.managed_kind ? triggerNames[rule.managed_kind] : rule.unit==="r"?"盈利达到 R":rule.unit==="above"?"价格 ≥":"价格 ≤"}
                {" "}{rule.value} · {existing.length} 笔 → {rule.skip?existing.length:members.length} 笔</RuleChoice>
              {!rule.skip && members.length>1 && referencesHolding(rule) &&
                <MobileSelect label="参考持仓" value={rule.triggerTicket??""} disabled={blocked}
                  items={[{value:"",label:"请选择参考持仓"},...members.map(o=>({value:o.ticket,label:"#"+o.ticket+" · "+price(o.lots)+" 手"}))]}
                  onChange={triggerTicket=>configure({triggerTicket})}/>}
              {!rule.skip && rule.action==="fixed" && members.map(o=>{
                const alias=o.position && host && liveAlias(host,o.position.position_id);
                return <label key={o.ticket}>#{o.ticket} 平仓手数<Input inputMode="decimal" required disabled={blocked}
                  value={rule.targetLots?.[o.ticket] ?? (alias && previous?.target_lots?.[alias]) ?? rule.lots ?? ""}
                  onChange={e=>configure({targetLots:{...rule.targetLots,[o.ticket]:e.target.value}})}/></label>;
              })}
            </div>)}
            {savedRules.rules.some(rule=>!rule.group) && <p>逐笔规则应用于新加入的持仓。</p>}
          </> :
            !composer && <PositionRules fixed rules={rules} change={updateRules} disabled={blocked} context={ruleContext}/>}
        </section>
        {composer ? <div className="plan-editor-modules">
          <PlanRuleModule name="protection" rules={rules} change={updateRules} context={ruleContext}
            open={openModule==="protection"} onToggle={moduleToggle("protection")} disabled={blocked}/>
          <PlanModule name="add" summary={scaleSummary(scale)} open={openModule==="add"} onToggle={moduleToggle("add")} disabled={blocked}>
            {selected.length>1 && <MobileSelect label="加仓原仓" value={scaleTarget ?? ""} disabled={blocked}
              items={[{value:"",label:"选择已托管的原仓"},...selected
                .map(order=>({value:order.ticket,label:`#${order.ticket} · ${order.symbol}`}))]}
              onChange={ticket=>{touch();setScaleTarget(ticket || undefined);}}/>}
            {scaleEditor || <p className="more-description">请选择一笔已托管的原仓，再设置加仓。</p>}
            {scale && !scaleEditor && <Button type="button" variant="plain" disabled={blocked}
              onClick={()=>{touch();setRecipe(undefined);setScale(undefined);}}>移除加仓</Button>}
          </PlanModule>
          <PlanRuleModule name="exit" rules={rules} change={updateRules} context={ruleContext}
            open={openModule==="exit"} onToggle={moduleToggle("exit")} disabled={blocked}/>
        </div> : !savedRules && scaleEditor}
        {!!manual.length && (newRules.some(needsRisk)||scale?.policy?.once?.unit==="r") && <TradingDisclosure title="原始止损（可选）">
          <p>默认以接管时的止损计算 R。指定原始止损只影响计算。</p>
          {manual.map(o=><label key={o.ticket}>#{o.ticket} 原始止损
            <Input inputMode="decimal" placeholder={"接管止损 "+price(o.sl)} value={sl[o.ticket]??""} onChange={e=>setSL({...sl,[o.ticket]:e.target.value})}/></label>)}
        </TradingDisclosure>}
        {scale && <>
          <p>加仓会新增敞口，请设置执行限额。</p>
          <div className="trading-field-pair">
            <label>最大点差<Input required inputMode="decimal" pattern="[0-9]+([.][0-9]{1,10})?" value={spread} onChange={e=>setSpread(e.target.value)}/></label>
            <label>最大偏差<Input required inputMode="decimal" pattern="[0-9]+([.][0-9]{1,10})?" value={deviation} onChange={e=>setDeviation(e.target.value)}/></label>
          </div>
          {!host && <label>账户风险上限（USD）<Input required inputMode="decimal" pattern="[0-9]+([.][0-9]{1,10})?" value={budget} onChange={e=>setBudget(e.target.value)}/></label>}
          <label>单笔风险上限（USD）<Input required inputMode="decimal" pattern="[0-9]+([.][0-9]{1,10})?" value={loss} onChange={e=>setLoss(e.target.value)}/></label>
        </>}
  </>;
  const actions = <footer className={picker && !draft ? "mobile-sheet-actions oms-actions transfer-footer" : "mobile-sheet-actions trading-actions oms-actions"}>
      {draft && <Button type="button" variant="outline" disabled={busy} onClick={()=>done(draft)}>查看草稿</Button>}
      {composer && !draft && <Button type="button" variant="outline" disabled={blocked || !selected.length || (!rules.length && !scale)}
        onClick={event=>{if((document.getElementById(formId) as HTMLFormElement | null)?.reportValidity())void submit(true);}}>保存草稿</Button>}
      <Button type="submit" form={formId} disabled={blocked||(needsConfirmation&&!acknowledged)||(!draft&&(!selected.length || (!!composer&&!rules.length&&!scale) || (!!target && !eligible.some(p=>p.id===target))))}>
        {busy?"处理中…":uncertain?"核对批准结果":review?"批准并启用管理":draft?"重新审阅":composer?"审阅计划":(start.join?"审阅加入 · ":renewing?"审阅修改 · ":"审阅交接 · ")+selected.length+" 笔"}
      </Button>
    </footer>;
  return <form id={formId} className="mobile-trading plan-amend holding-handoff" onChange={touch}
    onSubmit={e=>{e.preventDefault();void submit();}}>
    {(!picker || draft) && <header>{(draft || !composer) && <strong>{draft?.spec.title??"选择持仓"}</strong>}
      {!draft && start.join && <p>{start.source?.spec.title}</p>}
      <AccountIdentity account={account} compact /></header>}
    {!draft && <>
      {picker ? <TransferPicker account={account} source={sourceId || undefined} scopes={scopes} scope={activeScope} changeScope={setManualScope} pool={pool} selected={selected}
        targets={eligible.filter(p=>p.id!==sourceId)} target={target} disabled={blocked}
        select={next=>{touch();setCombine(false);setSelected(next);setTarget("");setScale(undefined);setScaleTarget(undefined);setRecipe(undefined);setRules([]);setBindings({});}}
        choose={id=>{touch();setTarget(id);setRecipe(undefined);setRules([]);setScale(undefined);setScaleTarget(undefined);setBindings({});}}/> :
      <section className="holding-list">
        {!visibleOrders.length && <p>{scopeSymbol || scopeSide ? "没有符合计划范围的持仓" : "当前没有持仓"}</p>}
        {visibleOrders.map(o=>{
          const active=selected.includes(o);
          const reason=start.join && o.position?.manager_plan_id===start.source?.id?"已在计划内":Number(o.sl)<=0?"未设止损":!compatible(o)?"品种或方向不同":"";
          const Icon=active?CheckCircle2:Circle;
          return <Button variant="plain" key={o.ticket} type="button" aria-pressed={active}
            disabled={blocked||!!reason} onClick={()=>{touch();setTarget((start.join||start.edit)?start.source?.id??"":"");if(!composer&&!pending)setScale(undefined);setScaleTarget(undefined);setCombine(false);setSelected(active?selected.filter(x=>x!==o):[...selected,o]);}}>
            <Icon size={18}/><span><strong>{o.symbol} · {o.order_type==="buy"?"多":"空"} <span className="holding-volume">{price(o.lots)} 手</span></strong>
              <small>#{o.ticket} · {reason||(o.position && !o.position.manager_plan_id?"已解除托管":label(o.position?.manager_plan_id??null))}</small></span>
            <span>{price(o.open_price)}<small>SL {price(o.sl)}</small></span></Button>;
        })}
      </section>}
      {!!selected.length && <>
        {manual.length>1 && <RuleChoice checked={combine} disabled={blocked}
          onChange={checked=>setCombine(checked)}>将这 {manual.length} 笔新接管持仓归为同一次交易机会</RuleChoice>}
        {!picker && !composer && !start.join && !start.edit && <MobileSelect label="交给" value={target} disabled={blocked} items={[{value:"",label:"新建管理计划"},...eligible.map(p=>({value:p.id,label:(p.id===start.source?.id?"保留原计划 · ":"")+p.spec.title}))]}
          onChange={v=>{
            touch();setTarget(v);setRecipe(undefined);setRules([]);setScale(undefined);setScaleTarget(undefined);
          }}/>}
        {picker && !savedRules ? <details className="transfer-options" ref={transferOptions}>
          <summary>{start.manualOnly && !rules.length && !scale ? "设置持仓规则" : "计划设置与持仓规则"}</summary>{options}
        </details> : options}
      </>}
    </>}
    {draft && <p>{start.edit || draft.approved_version ? `当前生效 v${draft.approved_version ?? "—"} → 待批准 v${draft.version} · ` : ""}管理至 {draft.spec.management_end==="until_flat"?"全部平仓":displayTime(draft.spec.expires_at)}
      {draft.spec.steps.some(s=>s.module==="add") && <><br/>账户风险上限 {draft.spec.max_account_risk_usd} USD</>}</p>}
    {draft?.spec.add_deadline && <p>加仓截止 {displayTime(draft.spec.add_deadline)} · 最多 {draft.spec.max_adds} 次</p>}
    {review && <>
      <ReviewNotice tone={review.immediate.length?"warning":"info"}
        title={review.immediate.length?"生效后可立即执行 "+review.immediate.length+" 项":"交接时不发券商指令"}/>
      {Object.keys(draft?.spec.external??{}).length>1 && <p>{review.group_external?
        "新接管持仓归入同一交易组，共用组风险额度":"新接管持仓逐笔建组"}。已有持仓保留原组。</p>}
      <ExitQueueReview queue={review.exit_queue}/>
      {review.steps.map(step=>step.scope_change && <p key={step.step_id}>
        整组退出 · {step.scope_change.previous_count} 笔 → {step.scope_change.count} 笔 · {price(step.scope_change.previous_lots)} → {price(step.scope_change.lots)} 手
        {!!step.scope_change.added.length && <><br/>新增 #{step.scope_change.added.join("、#")}</>}
        {step.allocation_change && <><br/>按实际余量重分 {step.allocation_change.count} 份 · 原 {step.allocation_change.retired.length} 条已用条件不会重复执行</>}
        {step.scope_change.reference && <> · 参考 #{step.scope_change.reference}</>}
      </p>)}
      {Object.entries(review.holdings!).map(([alias,h])=><section className="handoff-review-item" key={alias}>
        <strong>#{h.ticket} · {price(h.lots)} 手</strong>{h.fill_guard && <small> · 继承 v{h.fill_guard.version} 成交柱一次保护{h.fill_guard.state.protection_retry?"（重新授权）":""}</small>}
        <p>{h.from_plan===draft?.id?"当前计划持仓 · 规则沿用":label(h.from_plan)+" → "+draft?.spec.title}</p>
        <p>SL {price(h.sl)} · TP {Number(h.tp)?price(h.tp):"未设"}</p>
        <p>{h.basis==="specified"?"手填原始止损":h.basis==="entry"?"初始止损":"接管止损"} {h.initial_sl?price(h.initial_sl):"未知"}</p>
        {h.prior.filter(p=>p.state==="interrupted").map(p=><div key={p.step_id}><p>原分批退出已中断，本次不会重发。</p>
          <ExitReceipts items={p.targets??[]}/></div>)}
        {h.prior.filter(p=>p.state==="removed").map(p=><p key={p.step_id} role="alert">将停用 · {p.group_exit?"整组退出":p.module==="add"?"同向加仓":p.module==="protection"?"持仓保护":p.module==="exit"?"逐笔平仓":"原规则"}</p>)}
        {draft && draft.spec.steps.filter(s=>s.trigger===alias && s.condition?.scale).map(s=>
          <ScaleReview tick={account.snapshot.instruments?.find(i=>i.symbol===s.intent.symbol)?.tick_size} key={s.id} accountId={account.id} spec={draft.spec} step={s} ticket={h.ticket}/>)}
        {review.steps.filter(s=>s.alias===alias).map(s=>draft?.spec.steps.some(item=>item.id===s.step_id&&item.condition?.scale)?<ScaleSummary key={s.step_id} step={draft.spec.steps.find(item=>item.id===s.step_id)}/>:<div className="handoff-impact" key={s.step_id}><p>
          {s.state==="completed"?"已完成":s.state==="immediate"?"立即执行":s.state==="preserved"?"保留保护":s.change==="kept"?"沿用":"新增"}
          {" · "}{s.tp!=null ? `券商 TP ${price(s.current_tp)} → ${Number(s.tp) ? price(s.tp) : "清除"} · 保留 SL ${price(s.stop)}` :
            <>{s.trigger_kind ? [triggerNames[s.trigger_kind],s.exit_condition?.candle?.timeframe,s.level].filter(Boolean).join(" ") : `${s.side ?? ""} ${s.comparison ?? ""} ${price(s.level)}`}
            {" · "}{s.module==="add"?"同向加仓 "+price(s.lots)+" 手":s.targets?.[0]?.schedule?"平 1 份":s.targets?(s.original_fraction==="1/3"?"逐笔平原仓 1/3":s.original_fraction?"逐笔平原仓 "+Number(s.original_fraction)*100+"%":"整组平仓"):s.module==="protection"?"保护至 "+price(s.stop??h.entry):"平仓 "+(s.lots?price(s.lots)+" 手":"已确认")}</>}</p>
          {s.remaining_lots!=null && <p>预计余仓 {price(s.remaining_lots)} 手</p>}
          {s.module==="add" && <>
            <p>{s.requires_break_even?"要求原仓已保本":"无需原仓保本"} · 独立止损 {price(s.stop)}</p>
            <p>预计最大新增风险 {price(s.worst_risk)} USD · 可用 {price(s.available)} USD</p>
            <p>当前组风险 {price(s.group_risk)} / {draft?.spec.group_budget_usd} USD · 账户风险 {price(s.account_risk)} USD</p>
          </>}
          {s.targets?.map(t=><p key={t.alias}>{t.future?"本次加仓":`#${t.ticket} · 入场 ${price(t.entry)} · 平 ${price(t.lots)} 手 · 余 ${price(t.remaining_lots)} 手 · SL ${price(t.stop)} · TP ${Number(t.current_tp)?price(t.current_tp):"未设"}`}
            {t.reset && <><br/>原分 {t.reset.previous} 份，已平 {price(t.reset.closed)} 手。余仓 {price(t.reset.remaining)} 手重新分 {t.reset.count} 份。</>}
            {t.schedule && <><br/>余下各份手数 · {t.schedule.map(v=>price(v)).join(" / ")}</>}
            {t.requires_broker_tp_clear&&" · 先核对止盈已清除"}</p>)}
        </div>)}
      </section>)}
    </>}
    {needsConfirmation && <RuleChoice disabled={blocked} checked={acknowledged}
      onChange={checked=>setAcknowledged(checked)}>{resets?"我已核对已平手数，同意结束原安排并按余仓重新分批":"我已核对并同意停用上述规则"}</RuleChoice>}
    {conflict ? <section className="manual-review">
      <ReviewNotice tone="error" title="交接冲突 · 未变更管理权">
        <p>{error}</p><p>请核对最新持仓与管理者。已完成的动作不会重复执行。</p></ReviewNotice>
      {!!selected.length && <><strong>审阅时的持仓</strong><dl>
        {selected.map(o=><div key={o.ticket}><dt>#{o.ticket}</dt><dd>{price(o.lots)} 手 · 止损 {price(o.sl)}</dd></div>)}
      </dl></>}
    </section> : error && <div role="alert">{error}</div>}
    {composer && !draft && <Button type="button" variant="plain" disabled={busy}
      onClick={()=>composer.back({title,rules,scale,hours})}>返回新建计划</Button>}
    {footer ? createPortal(actions, footer) : actions}
  </form>;
}
