import PlanValidation from "./PlanValidation";
import { useTradingEnvironment } from "./environment";
import { existingGuard, watchAdjustment } from "./watchAdjustment";
import { RuleChoice } from "./RuleChoice";
import { stopSummary } from "./StopFields";
import { ReviewNotice } from "./ReviewNotice";
import ExitQueueReview from "./ExitQueueReview";
import { rebindRules } from "./recipeBinding";
import { createPortal } from "react-dom";
import { useEffect, useRef, useState } from "react";
import { LockKeyhole, LogIn } from "lucide-react";
import { PlanModule } from "./PlanModules";
import { TradingCard, EntryGroup, EntryRow } from "./EntryRows";
import PlanTemplates from "./PlanTemplates";
import PositionRules, {exitSteps, triggerNames, type Rule, type RuleContext} from "./PositionRules";
import { ApiError, errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { displayTime } from "../displayTime";
import { type AmendmentReview, type PendingAmendment, type Plan, type Recipe, type Spec, type Step } from "./trading";
import { price } from "./format";

type Props = {
  account:import("./trading").Account;
  continuousAvailable: boolean;
  focusModule?: string | null;
  footer?: HTMLDivElement | null;
  summary(spec: Spec): React.ReactNode; plan: Plan; accountId: string; accountIdentity: React.ReactNode; disabled: boolean; done(result?: Plan): void;
  saved(plan: Plan): void;
  busyChanged?(busy: boolean): void; dirtyChanged?(dirty: boolean): void;
  attempt?: PendingAmendment;
  remember(attempt?: PendingAmendment): Promise<void>;
  ruleContext?:RuleContext;
};

export function ruleValues(step:Step) {
  const {intent:i,condition:c}=step;
  const share=i.original_fraction;
  const fraction=share && /^\d+(\.\d+)?$/.test(share)?Number((Number(share)*100).toFixed(8))+"%":share;
  return [
    ["触发",c && [triggerNames[c.kind]??({at_or_above:"≥",at_or_below:"≤",immediate:"立即"} as Record<string,string>)[c.kind],
      c.managed_exit?.candle?.timeframe,c.threshold && c.threshold+(c.source==="mt4_r_v1"?"R":"")].filter(Boolean).join(" ")],
    ["止损",c?.managed_exit?.protection ? stopSummary(c.managed_exit.protection) : i.sl_policy==="entry_break_even_v1"?"保本":i.sl_policy==="confirmed_trail_v1"?"跟随确认 K 线":i.sl],
    ["止盈",i.tp==="0"?"清除":i.tp],
    ["平仓",i.close_remaining?"全部余仓":step.portions?"每次 1/"+step.portions:fraction?"原仓 "+fraction:i.action==="close"&&i.lots?i.lots+" 手":undefined]
  ] as const;
}

function AmendmentChanges({before,after}:{before:Spec;after:Spec}){
  const pending=new Set(after.steps);
  const rows:React.ReactNode[]=[];
  function add(old?:Step,next?:Step){
    const rule=next??old!;
    if(rule.intent.action==="open"||rule.intent.action==="cancel")return;
    const label=rule.defensive||rule.module==="protection"||(!rule.module&&rule.intent.action==="modify"&&rule.intent.tp==null)?"保护":"平仓";
    const prior=old&&ruleValues(old),current=next&&ruleValues(next);
    const parts=ruleValues(rule).flatMap(([field],i)=>{
      const a=prior?.[i][1],b=current?.[i][1];
      if(a===b||(!a&&!b))return [];
      return [<div key={field}><dt>{field}</dt><dd>{old&&next?<>{a||"—"} → {b||"—"}</>:a||b}</dd></div>];
    });
    if(parts.length)rows.push(<div className="amend-delta" key={(next?"next":"removed")+rule.id}>
      <b>{!old?"新增":!next?"移除":"修改"} · {label}</b><dl className="plan-sheet-facts">{parts}</dl></div>);
  }
  for(const old of before.steps){
    const match=Array.from(pending).find(s=>s.id===old.id || (old.rule_id && s.rule_id===old.rule_id));
    if(match)pending.delete(match);
    add(old,match);
  }
  for(const next of pending)add(undefined,next);
  const end = (spec: Spec) => spec.management_end === "until_flat" ? "全部平仓" : displayTime(spec.expires_at);
  if(before.expires_at!==after.expires_at)rows.push(<p key="expiry">管理至 · {end(before)} → {end(after)}</p>);
  return rows.length?<section className="amend-changes"><strong>关键变化 · 当前 → 修改后</strong>{rows}</section>:null;
}

type DraftRule = Rule & {stepId?: string; original?: Step; originalAction?: string};

const messages: Record<string, string> = {
  WATCH_POLICY: "请逐票核对保本方向与止盈距离，保本须在入场价与止盈之间",
  INCOMPLETE_SCOPE: "持仓范围已变化，请返回详情重新审阅",
  POSITION_CHANGED: "持仓或止损已变化，请先核对订单",
  MANAGEMENT_CONFLICT: "持仓已交给其他计划",
  ENTRY_LOCKED: "已成交入场不可修改",
  QUOTE_STALE: "等待新报价后再试",
  SHARE_UNEXECUTABLE: "平仓手数与余仓或最小手数不符",
  PLAN_EXPIRED: "请延长管理期限",
  RECONCILIATION_REQUIRED: "请等待上一笔指令确认",
  UNSUPPORTED_RULE: "此计划包含暂不支持换版的规则",
};

export default function PlanAdjustment({ account, continuousAvailable, focusModule, footer,plan, accountId, accountIdentity, disabled, done, saved: onSaved, busyChanged, dirtyChanged, summary, attempt, remember, ruleContext}: Props) {
  const { trading, now: businessNow } = useTradingEnvironment();
  const renewal = plan.state==="expired" && plan.workflow?.phase==="renewal";
  const pending = plan.approved_version !== plan.version && (!plan.workflow || !!plan.workflow.candidate_version);
  const [draft, setDraft] = useState<Plan | undefined>(attempt?.draft ?? (pending ? plan : undefined));
  const [uncertain,setUncertain] = useState(!!attempt);
  const [version,setVersion] = useState(plan.version);
  const [baseSpec,setBaseSpec] = useState(plan.spec);
  const [extra,setExtra] = useState<DraftRule[]>([]);
  const [editableIds,setEditableIds] = useState<string[]>([]);
  const [template,setTemplate] = useState<{source: Pick<Recipe,"template_id"|"version">; count:number}>();
  const [review, setReview] = useState<AmendmentReview | undefined>(attempt?.review);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const watch = !!plan.watch_protection && !renewal;
  const draftLevels=watch && pending ? plan.spec.steps.filter(s=>s.intent.sl_policy==="entry_break_even_v1").map(s=>s.condition?.threshold) : [];
  const [guard, setGuard] = useState(draftLevels.length===Object.keys(plan.spec.positions??{}).length &&
    new Set(draftLevels).size===1 ? draftLevels[0]??"" : "");
  const [target,setTarget] = useState(watch && pending ? plan.spec.steps.find(s=>s.intent.action==="modify" && s.intent.tp)?.intent.tp??"" : "");
  const [exit, setExit] = useState("");
  const [share, setShare] = useState("50");
  const [hours, setHours] = useState("");
  const [continuousChoice, setContinuousChoice] = useState<boolean>();
  const canContinue = renewal && continuousAvailable && baseSpec.schema_version === 2 && !baseSpec.split_entry &&
    !!(baseSpec.management_rules || baseSpec.steps.some(s => s.module === "protection" || s.module === "exit")) &&
    baseSpec.steps.every(s => (s.module !== "entry" || !!baseSpec.entry_deadline) &&
      (s.module !== "add" || !!baseSpec.add_deadline));
  const untilFlat = canContinue && (continuousChoice ?? !pending);
  const duration = untilFlat ? "" : hours;
  const keys = useRef({save: crypto.randomUUID(), apply: attempt?.key ?? crypto.randomUUID()});
  const request = useRef<Spec | undefined>(undefined);
  useEffect(() => {
    if (!attempt) return;
    setDraft(attempt.draft);
    setReview(attempt.review);
    setUncertain(true);
    keys.current.apply = attempt.key;
  }, [attempt]);
  function resetRequest() {
    request.current=undefined;
    keys.current={save:crypto.randomUUID(),apply:crypto.randomUUID()};
    dirtyChanged?.(true);
  }
  function editDraft(saved:Plan) {
    setVersion(saved.version);
    if (!watch && pending && saved.version===plan.version) {
      const approved=new Set(plan.approved_spec?.steps.map(s=>s.id));
      const rules:DraftRule[]=[];
      const entryId = saved.spec.steps.find(step=>step.intent.action==="open")?.id;
      for (const s of saved.spec.steps) {
        const i=s.intent,c=s.condition;
        const brokerTp=i.action==="modify"&&i.tp!=null&&c?.kind==="immediate";
        if(approved.has(s.id)||!c||(!brokerTp&&!c.managed_exit&&!["mt4_r_v1","mt4_exit_v1"].includes(c.source??""))
          || (!brokerTp&&!c.managed_exit&&!["at_or_above","at_or_below"].includes(c.kind))||s.priority||(!s.portions && (s.targets?.length||s.trigger))
          || (c.source==="mt4_r_v1" && c.kind!=="at_or_above")
          || !i.position_step || i.position_step!==entryId || (s.after && s.after!==entryId))continue;
        const action=brokerTp?(Number(i.tp)?"broker_tp":"clear_tp"):s.portions?"portion":i.original_fraction==="1/3"?"third":i.original_fraction?"part":i.close_remaining?"all":i.action==="close"&&i.lots?"fixed":
          i.sl_policy==="entry_break_even_v1"?"be":i.sl_policy==="confirmed_trail_v1"?"trail":i.sl?"stop":undefined;
        if(!action)continue;
        rules.push({stepId:s.id,exit_window_seconds:s.exit_window_seconds,exit_offset:s.exit_offset,value:s.exit_offset?.base??c.threshold??"",unit:c.source==="mt4_r_v1"?"r":c.kind==="at_or_below"?"below":"above",
          action,portions:s.portions,defensive:s.defensive,stop:i.sl,tp:i.tp,lots:i.lots,percent:action==="part"?String(Number(i.original_fraction)*100):"",afterEntry:!!s.after,
          managed_kind:c.managed_exit?c.kind:undefined,managed_exit:c.managed_exit,retain_broker_tp:s.retain_broker_tp,
          original:s,originalAction:action});
      }
      setExtra(rules);
      setEditableIds(rules.flatMap(rule=>rule.original?[rule.original.id]:[]));
      setBaseSpec(saved.spec);
    }
    if (renewal) setContinuousChoice(saved.spec.management_end === "until_flat");
    resetRequest(); setDraft(undefined); setReview(undefined); setError("");
  }
  const entry = baseSpec.steps.find(s => s.intent.action === "open");
  const holding = plan.broker_review?.orders.find(o => o.status === "position");
  const invalid = [guard,exit,duration,target].some(v => v && (!/^\d+(\.\d{1,8})?$/.test(v) || Number(v) <= 0)) ||
    (exit && (!/^\d+$/.test(share) || Number(share) < 1 || Number(share) > 100)) ||
    (!untilFlat && !hours && (renewal || (baseSpec.expires_at??Infinity) <= businessNow())) || Number(duration) > 8760;
  const hasChanges = watch ? guard || target : untilFlat || guard || exit || hours || extra.length;
  function candidate(): Spec {
    if(watch)return watchAdjustment(plan,guard,target);
    const term = untilFlat ? {management_end:"until_flat" as const, expires_at:null}
      : hours ? {management_end:"fixed" as const, expires_at:businessNow()+Math.round(Number(hours)*3600000)} : {};
    if (renewal && (Object.keys(baseSpec.positions??{}).length || Object.keys(baseSpec.external??{}).length)) {
      const positions:Record<string,string>={};
      for(const alias of [...Object.keys(baseSpec.positions??{}),...Object.keys(baseSpec.external??{})]){
        const binding=plan.conditions?.find(c=>c.step_id===alias && c.version===plan.approved_version)?.evidence;
        if (!binding?.position_id || binding.transferred_to) throw new Error("持仓范围已变化，请从管理持仓重新核对");
        positions[alias]=binding.position_id;
      }
      if(new Set(Object.values(positions)).size!==plan.workflow?.positions) throw new Error("请核对全部在管余仓");
      return {...baseSpec,positions,external:undefined,takeover:undefined,group_external:undefined,
        ...term};
    }
    if (!entry) throw new Error("无法核对原始入场");
    const {symbol,rule_version,max_loss_usd,max_spread,max_deviation} = entry.intent;
    const base = {symbol,rule_version,max_loss_usd,max_spread,max_deviation,position_step:entry.id};
    const restored = new Map<string,Step>();
    const additions = extra.map(rule=>{
      const original=rule.original;
      const i=original?.intent ?? entry.intent;
      const [change]=exitSteps([rule],{symbol:i.symbol,rule_version:i.rule_version,max_loss_usd:i.max_loss_usd,
        max_spread:i.max_spread,max_deviation:i.max_deviation},entry.id);
      const step:Step = {...original,...change,id:rule.stepId ?? crypto.randomUUID(),
        module:change.intent.action==="modify"?"protection":"exit"};
      if (original && rule.originalAction===rule.action) {
        step.condition=change.condition;
        step.intent={...original.intent,...change.intent};
      }
      if(original)restored.set(original.id,step);
      return step;
    });
    const steps:Step[] = baseSpec.steps.flatMap(s => {
      const edited=restored.get(s.id);
      if(editableIds.includes(s.id))return edited?[edited]:[];
      return [{...s,module:s.module ?? (s.intent.action==="modify"?"protection":s.intent.action==="close"?"exit":"entry")}];
    });
    const condition = (threshold:string) => ({kind:"at_or_above",source:"mt4_r_v1",threshold});
    if (guard) steps.push({id:crypto.randomUUID(), after:entry.id, module:"protection", condition:condition(guard),
      intent:{...base,action:"modify",sl_policy:"entry_break_even_v1"}});
    if (exit) steps.push({id:crypto.randomUUID(), after:entry.id, module:"exit", condition:condition(exit),
      intent:{...base,action:"close",original_fraction:String(Number(share)/100)}});
    steps.push(...additions.filter((_,index)=>!extra[index].original));
    const stepIds = new Set(steps.map(step=>step.id));
    const source = baseSpec.template_source;
    const templateSource = template ? {...template.source,instances:[additions.slice(0,template.count).map(step=>step.id)]}
      : source?.instances?.every(group=>group.every(id=>stepIds.has(id))) ? source : undefined;
    return {...baseSpec,schema_version:2,steps,template_source:templateSource,
      ...term};
  }
  async function run(action:"save"|"preview"|"apply") {
    if (disabled || busy) return;
    setBusy(true); busyChanged?.(true); setError("");
    try {
      if (action === "apply" && review && draft) {
        await remember({draft,review,key:keys.current.apply});
        const result = await trading.apply(accountId,draft,review.review_digest,keys.current.apply);
        await remember();
        done(result); return;
      }
      const saved = draft ?? await trading.save({account_id:accountId,plan_id:plan.id,expected_version:version,
        idempotency_key:keys.current.save,spec:request.current ??= candidate()});
      setDraft(saved); dirtyChanged?.(false);
      if (!draft) onSaved(saved);
      if (action === "save") { done(saved); return; }
      const result = await trading.review(accountId,saved.id);
      if (result.version !== saved.version || result.digest !== saved.digest || result.approved_version !== saved.approved_version)
        throw new Error("计划已更新，请返回详情重新打开");
      if (result.issues.length) throw new Error(result.issues.map(code => messages[code] ?? code).join("、"));
      if (!result.review_digest) throw new Error("缺少审阅依据，请刷新");
      setReview(result);
    } catch(e) {
      const unknown=action==="apply" && (!(e instanceof ApiError) || e.status>=500 || e.status===408 || !!e.retryable);
      setUncertain(unknown);
      if(!unknown){await remember();setReview(undefined);}
      setError(unknown?"批准结果尚未确认，请核对原请求，避免重复操作。":errorMessage(e));
    }
    finally { setBusy(false); busyChanged?.(false); }
  }
  const priorLevel=(ticket:string)=>{
    const id=plan.managed_positions?.find(p=>p.ticket===ticket)?.position_id;
    return id && existingGuard(plan,id);
  };
  const excluded = watch && plan.broker_review?.orders.filter(o=>o.status==="pending").map(o=>"#"+o.ticket).join("、");
  const blocked = busy || disabled;
  const immediate = review?.immediate.length;
  const deferred = !!review?.deferred_levels?.length;
  const [showProtection,setShowProtection] = useState(focusModule==="protection");
  const [showExit,setShowExit] = useState(focusModule==="exit");
  const actions = <footer className="trading-actions mobile-sheet-actions oms-actions">
      {draft && !uncertain && <Button disabled={busy} variant="outline" onClick={()=>editDraft(draft)}>返回调整</Button>}
      {!draft && <Button variant="outline" disabled={blocked || !!invalid || !hasChanges} onClick={() => void run("save")}>保存草稿</Button>}
      <Button disabled={blocked || (!draft && (!!invalid || !hasChanges))} onClick={() => void run(review ? "apply":"preview")}>
        {uncertain ? "核对批准结果" : review ? deferred && !immediate ? "批准并等待行情" : "批准并应用" : "审阅修改"}</Button>
    </footer>;
  return <div className="mobile-trading plan-amend">
    <TradingCard>
      {accountIdentity}
      {excluded && <p>不含余挂 {excluded}。这些票仍可能成交，成交后沿用入场批准版 v{plan.approved_version} 的保护。</p>}
      {plan.watch_scope && <p>上次持仓保护 v{plan.watch_scope.version} · 本次覆盖审阅时所有在管持仓。</p>}
      <small>{draft ? "审阅修改 · " : ""}v{plan.approved_version} {draft ? "→ v"+draft.version : renewal?"· 已到期，批准前动态管理暂停":"· 当前版本保持生效"}</small>
      {renewal && !draft && plan.broker_review?.orders.filter(o=>o.status==="position").map(o=>
        <p key={o.ticket}>{o.symbol} · #{o.ticket} · {price(o.lots)} 手 · SL {price(o.sl)} · TP {price(o.tp)}</p>)}
      {!renewal && !watch && !draft && <strong>{holding?.symbol} · #{holding?.ticket} · 有效止损 {holding?.sl}</strong>}
    </TradingCard>
    {draft ? <>
      {review && <ReviewNotice tone={immediate||deferred?"warning":"info"} title={immediate?"生效后即可执行":deferred?"批准后等待行情":"当前没有即时动作"}>
        {deferred && <p>有 {review.deferred_levels?.length} 条规则等待可交易报价。恢复后自动重新判断，达到条件可能立即执行。等待期间保留券商原止损。</p>}
        {review.steps.filter(s => s.state === "immediate").map(s =>
          <p key={s.step_id}>{s.alias && review.holdings?.[s.alias] && "#"+review.holdings[s.alias].ticket+" · "}{s.tp!=null ? "设置止盈 "+price(s.tp) : s.module === "protection" ? "收紧至 "+price(s.stop || review.entry) : "平仓 "+s.lots+" 手"}</p>)}
        {review.holdings ? Object.entries(review.holdings).map(([alias,h])=>
          <p key={alias}>#{h.ticket} · 余仓 {price(h.lots)} 手 · SL {price(h.sl)} · TP {price(h.tp)}{h.fill_guard && <small> · 继承 v{h.fill_guard.version} 成交柱一次保护{h.fill_guard.state.protection_retry?"（重新授权）":""}</small>}</p>)
          : <p>#{review.ticket} · 余仓 {price(review.lots)} 手 · 已成交入场不会重复执行</p>}</ReviewNotice>}
      {review && !watch && plan.approved_spec && <AmendmentChanges before={plan.approved_spec} after={draft.spec}/>}
      <ExitQueueReview queue={review?.exit_queue}/>
      {review&&watch&&draft&&!uncertain&&<PlanValidation account={account} plan={draft} current candidate/>}
      {review && <section><strong>执行影响</strong><dl className="plan-sheet-facts">
        {review.steps.filter(s => s.module !== "entry").map(s => <div key={s.step_id}>
          <dt>{s.alias && review.holdings?.[s.alias] && "#"+review.holdings[s.alias].ticket+" · "}{s.state === "preserved" ? "保留原值" : s.state === "completed" ? "已完成" : s.change === "kept" ? "沿用" : "新增"} · {s.module === "protection" ? "保护" : "平仓"}</dt>
          <dd>{s.tp!=null ? `TP ${price(s.current_tp)} → ${price(s.tp)} · 保留 SL ${price(s.stop)}`
            : s.trigger_kind ? [triggerNames[s.trigger_kind],s.exit_condition?.candle?.timeframe,s.level].filter(Boolean).join(" ")
            : `${s.side ?? ""} ${s.comparison ?? ""} ${price(s.level)}`}
            <small>{s.module === "exit" ? `平仓 ${price(s.lots)} 手 · 预计余仓 ${price(s.remaining_lots)} 手`
            : s.tp==null && (s.alias && review.holdings?.[s.alias] ?
              "当前止损 "+price(review.holdings[s.alias].sl)+(s.state==="completed"||s.state==="preserved"?" · 保留现有保护":" → 保本 "+price(s.stop || review.holdings[s.alias].entry))
              : (review.current_sl?"当前止损 "+price(review.current_sl)+" → ":"")+"目标止损 "+price(s.stop || review.entry))}</small></dd>
        </div>)}
        {review.removed?.map(id => <div key={id}><dt>移除</dt><dd>{id}</dd></div>)}
        <div><dt>管理至</dt><dd>{draft.spec.management_end==="until_flat"?"全部平仓":displayTime(draft.spec.expires_at)}</dd></div>
      </dl></section>}
      {review && watch && Object.entries(review.holdings??{}).map(([alias,h])=>
        <p key={h.ticket}>#{h.ticket} · 保本触发价 {priorLevel(h.ticket) || "未设置"} → {draft.spec.steps.find(s=>s.intent.position_step===alias && s.intent.sl_policy==="entry_break_even_v1")?.condition?.threshold || "未设置"}</p>)}
      <details><summary>当前批准的规则</summary>{plan.approved_spec && summary(plan.approved_spec)}</details>
      <details open={!review}><summary>修改后完整规则</summary>{summary(draft.spec)}</details>
    </> : <>
      {watch ? <section className="amend-modules plan-editor-modules" onChange={resetRequest}>
        <EntryGroup>{plan.broker_review?.orders.map(o=><EntryRow key={o.ticket} icon={LogIn}
          title={o.symbol+" · #"+o.ticket} hint={price(o.lots)+" 手 · "+(o.status==="position"?"持仓":"余挂")+" · SL "+price(o.sl)+" · TP "+price(o.tp)+(o.status==="position" && priorLevel(o.ticket)?" · 保本 "+priorLevel(o.ticket):"")}/>)}</EntryGroup>
        <p>仅调整当前持仓，持续管理至全部平仓。已保本或更优的止损不会放宽。</p>
        <label>保本触发价<Input inputMode="decimal" value={guard} disabled={blocked}
          placeholder="留空保留各票原保本规则" onChange={e=>setGuard(e.target.value)}/></label>
        <label>固定止盈价<Input inputMode="decimal" value={target} disabled={blocked}
          placeholder="留空保留各票原止盈" onChange={e=>setTarget(e.target.value)}/></label>
      </section> : renewal ? <section className="amend-modules plan-editor-modules" onChange={resetRequest}>
        <p>续管保留原规则及执行进度。到期后至重新批准前，OMS 不执行动态管理。请核对券商止损与止盈。</p>
        {canContinue && <RuleChoice checked={untilFlat} disabled={blocked} onChange={value => {
          setContinuousChoice(value); resetRequest();
        }}>持续管理至全部平仓</RuleChoice>}
        {!untilFlat && <label>从现在起管理几小时<Input inputMode="decimal" value={hours} placeholder="填写新的管理期限"
          onChange={e=>{setContinuousChoice(false);setHours(e.target.value);}}/></label>}
        <p>批准后，已满足条件的保本或平仓规则可能立即执行。请先审阅执行影响。</p>
        {summary(baseSpec)}
      </section> : <>
      <section className="amend-modules plan-editor-modules" onChange={resetRequest}>
        <EntryGroup><EntryRow icon={LogIn} title="入场" hint={`已成交 · ${price(holding?.lots)} 手`} end={<LockKeyhole size={16} aria-label="已锁定"/>}/></EntryGroup>
        <PlanModule name="protection" open={showProtection} onToggle={setShowProtection} summary={guard ? guard+"R 保本" : undefined}>
          <label>盈利达到多少 R 时移至入场价<Input inputMode="decimal" placeholder="例如 1" value={guard} onChange={e => setGuard(e.target.value)}/></label>
        </PlanModule>
        <PlanModule name="exit" open={showExit} onToggle={setShowExit} summary={exit ? exit+"R 平原仓 "+share+"%" : undefined}>
          <label>盈利达到多少 R<Input inputMode="decimal" placeholder="例如 2" value={exit} onChange={e => setExit(e.target.value)}/></label>
          <label>平原仓比例 %<Input inputMode="numeric" value={share} onChange={e => setShare(e.target.value)}/></label>
        </PlanModule>
        {baseSpec.entry_policy?.mode==="touch_v1"?<p>长期有效（GTC） · 管理至全部平仓</p>:<label>从现在起管理几小时<Input inputMode="decimal" value={hours} placeholder={baseSpec.management_end==="until_flat"?"留空则持续管理至全部平仓":"保留至 "+displayTime(baseSpec.expires_at)} onChange={e => setHours(e.target.value)}/></label>}
      </section>
      {!template && <PlanTemplates accountId={accountId} disabled={blocked} apply={(source,rules)=>{
        setTemplate({source:{template_id:source.template_id,version:source.version},count:rules.length});
        setExtra(old=>[...rebindRules(rules,ruleContext?.source),...old]);resetRequest();
      }}/>}
      <PositionRules fixed rules={extra} disabled={blocked} context={ruleContext} change={rules=>{
        // Changing a template's action or membership makes the rules custom.
        if(template && (rules.length < template.count || extra.slice(0,template.count).some((r,i)=>
          r.unit!==rules[i]?.unit || r.action!==rules[i]?.action || r.afterEntry!==rules[i]?.afterEntry)))setTemplate(undefined);
        const previous = new Map(extra.map(rule=>[rule.stepId,rule]));
        setExtra((rules as DraftRule[]).map(rule=>{
          const prior=previous.get(rule.stepId);
          if(prior && (prior.unit!==rule.unit || prior.action!==rule.action || prior.afterEntry!==rule.afterEntry))
            return {...rule,stepId:undefined};
          return rule;
        }));resetRequest();
      }}/>
      <p>沿用原始成交价和初始止损计算 1R。已有规则保留，留空的模块不会新增动作。</p>
      </>}
      {invalid && (!renewal || hours) && <p role="alert">请检查倍数、比例和管理期限。</p>}
    </>}
    {error && <p className="mobile-inline-error" role="alert">{error}</p>}
    {footer ? createPortal(actions, footer) : actions}
  </div>;
}
