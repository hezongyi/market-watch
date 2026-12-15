import { useRef, useState } from "react";
import { BadgeCheck, ChevronDown, LockKeyhole, LogIn, LogOut, ShieldCheck, TriangleAlert } from "lucide-react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { displayTime } from "../displayTime";
import { trading, type AmendmentReview, type Plan, type Spec, type Step } from "./trading";
import { price } from "./format";

type Props = {
  summary(spec: Spec): React.ReactNode; plan: Plan; accountId: string; accountLabel: string; disabled: boolean; done(): void;
  busyChanged?(busy: boolean): void; dirtyChanged?(dirty: boolean): void;
};

const messages: Record<string, string> = {
  POSITION_CHANGED: "持仓或止损已变化，请先核对订单",
  MANAGEMENT_CONFLICT: "持仓已交给其他计划",
  ENTRY_LOCKED: "已成交入场不可修改",
  QUOTE_STALE: "等待新报价后再试",
  SHARE_UNEXECUTABLE: "平仓手数与余仓或最小手数不符",
  PLAN_EXPIRED: "请延长管理期限",
  RECONCILIATION_REQUIRED: "请等待上一笔指令确认",
  UNSUPPORTED_RULE: "此计划包含暂不支持换版的规则",
};

export default function PlanAdjustment({plan, accountId, accountLabel, disabled, done, busyChanged, dirtyChanged, summary}: Props) {
  const pending = plan.approved_version !== plan.version;
  const [draft, setDraft] = useState<Plan | undefined>(pending ? plan : undefined);
  const [review, setReview] = useState<AmendmentReview>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [guard, setGuard] = useState("");
  const [exit, setExit] = useState("");
  const [share, setShare] = useState("50");
  const [hours, setHours] = useState("");
  const keys = useRef({save: crypto.randomUUID(), apply: crypto.randomUUID()});
  const request = useRef<Spec | undefined>(undefined);
  const entry = plan.spec.steps.find(s => s.intent.action === "open");
  const holding = plan.broker_review?.orders.find(o => o.status === "position");
  const invalid = [guard,exit,hours].some(v => v && (!/^\d+(\.\d{1,8})?$/.test(v) || Number(v) <= 0)) ||
    (exit && (!/^\d+$/.test(share) || Number(share) < 1 || Number(share) > 100)) ||
    (!hours && plan.spec.expires_at <= Date.now()) || Number(hours) > 8760;
  function candidate(): Spec {
    if (!entry) throw new Error("无法核对原始入场");
    const {symbol,rule_version,max_loss_usd,max_spread,max_deviation} = entry.intent;
    const base = {symbol,rule_version,max_loss_usd,max_spread,max_deviation,position_step:entry.id};
    const steps: Step[] = plan.spec.steps.map(s => ({...s,module:s.module ??
      (s.intent.action === "modify" ? "protection" : s.intent.action === "close" ? "exit" : "entry")}));
    const condition = (threshold:string) => ({kind:"at_or_above",source:"mt4_r_v1",threshold});
    if (guard) steps.push({id:crypto.randomUUID(), after:entry.id, module:"protection", condition:condition(guard),
      intent:{...base,action:"modify",sl_policy:"entry_break_even_v1"}});
    if (exit) steps.push({id:crypto.randomUUID(), after:entry.id, module:"exit", condition:condition(exit),
      intent:{...base,action:"close",original_fraction:String(Number(share)/100)}});
    return {...plan.spec,schema_version:2,steps,
      expires_at:hours ? Date.now()+Math.round(Number(hours)*3600000) : plan.spec.expires_at};
  }
  async function run(action:"save"|"preview"|"apply") {
    if (disabled || busy) return;
    setBusy(true); busyChanged?.(true); setError("");
    try {
      if (action === "apply" && review && draft) {
        await trading.apply(accountId,draft,review.review_digest,keys.current.apply);
        done(); return;
      }
      const saved = draft ?? await trading.save({account_id:accountId,plan_id:plan.id,expected_version:plan.version,
        idempotency_key:keys.current.save,spec:request.current ??= candidate()});
      setDraft(saved); dirtyChanged?.(false);
      if (action === "save") { done(); return; }
      const result = await trading.review(accountId,saved.id);
      if (result.version !== saved.version || result.digest !== saved.digest || result.approved_version !== saved.approved_version)
        throw new Error("计划已更新，请返回详情重新打开");
      if (result.issues.length) throw new Error(result.issues.map(code => messages[code] ?? code).join("、"));
      if (!result.review_digest) throw new Error("缺少审阅依据，请刷新");
      setReview(result);
    } catch(e) { setError(errorMessage(e)); setReview(undefined); }
    finally { setBusy(false); busyChanged?.(false); }
  }
  const blocked = busy || disabled;
  const immediate = review?.immediate.length;
  const Icon = immediate ? TriangleAlert : BadgeCheck;
  return <div className="mobile-trading plan-amend">
    <header>{!draft && <Button variant="plain" disabled={busy} onClick={done}>返回详情</Button>}<strong>{review || draft ? "审阅修改" : "调整计划"}</strong>
      <p>{accountLabel} · v{plan.approved_version} {draft ? "→ v"+draft.version : "· 当前版本保持生效"}</p></header>
    {draft ? <>
      {review && <section className="amend-banner" data-warn={!!immediate}><Icon size={20}/>
        <div><strong>{immediate ? "生效后即可执行" : "当前没有即时动作"}</strong>
        {review.steps.filter(s => s.state === "immediate").map(s =>
          <p key={s.step_id}>{s.module === "protection" ? "收紧至 "+price(s.stop || review.entry) : "平仓 "+s.lots+" 手"}</p>)}
        <p>#{review.ticket} · 余仓 {price(review.lots)} 手 · 已成交入场不会重复执行</p></div></section>}
      {review && <section><strong>本次修改</strong><dl className="plan-sheet-facts">
        {review.steps.filter(s => s.module !== "entry").map(s => <div key={s.step_id}>
          <dt>{s.state === "preserved" ? "保留原止损" : s.state === "completed" ? "已完成" : s.change === "kept" ? "沿用" : "新增"} · {s.module === "protection" ? "保护" : "平仓"}</dt>
          <dd>{s.side} {s.comparison} {price(s.level)}<small>{s.module === "protection" ?
            "保护至 "+price(s.stop || review.entry) : "平仓 "+price(s.lots)+" 手"}</small></dd>
        </div>)}
        {review.removed?.map(id => <div key={id}><dt>移除</dt><dd>{id}</dd></div>)}
        <div><dt>管理至</dt><dd>{displayTime(draft.spec.expires_at)}</dd></div>
      </dl></section>}
      <details><summary>当前批准的规则</summary>{plan.approved_spec && summary(plan.approved_spec)}</details>
      <details open={!review}><summary>修改后完整规则</summary>{summary(draft.spec)}</details>
    </> : <>
      <p>{holding?.symbol} · #{holding?.ticket} · 有效止损 {holding?.sl}</p>
      <section className="amend-modules" onChange={() => { dirtyChanged?.(true); request.current=undefined; keys.current.save=crypto.randomUUID(); }}>
        <div><LogIn size={19}/><b>入场</b><span>已成交 · {price(holding?.lots)} 手</span><LockKeyhole size={16}/></div>
        <details><summary><ShieldCheck size={19}/><b>保护</b><span>{guard ? guard+"R 保本" : "添加保本"}</span><ChevronDown size={16}/></summary>
          <label>盈利达到多少 R 时移至入场价<Input inputMode="decimal" placeholder="例如 1" value={guard} onChange={e => setGuard(e.target.value)}/></label></details>
        <details><summary><LogOut size={19}/><b>平仓</b><span>{exit ? exit+"R 平原仓 "+share+"%" : "添加减仓"}</span><ChevronDown size={16}/></summary>
          <label>盈利达到多少 R<Input inputMode="decimal" placeholder="例如 2" value={exit} onChange={e => setExit(e.target.value)}/></label>
          <label>平原仓比例 %<Input inputMode="numeric" value={share} onChange={e => setShare(e.target.value)}/></label></details>
        <label>从现在起管理几小时<Input inputMode="decimal" value={hours} placeholder={"保留至 "+displayTime(plan.spec.expires_at)} onChange={e => setHours(e.target.value)}/></label>
      </section>
      <p>沿用原始成交价和初始止损计算 1R。已有规则保留，留空的模块不会新增动作。</p>
      {invalid && <p role="alert">请检查倍数、比例和管理期限。</p>}
    </>}
    {error && <p className="mobile-inline-error" role="alert">{error}</p>}
    <footer className="trading-actions mobile-sheet-actions">
      {draft && <Button disabled={busy} variant="outline" onClick={done}>返回详情</Button>}
      {!draft && <Button variant="outline" disabled={blocked || !!invalid || !(guard || exit || hours)} onClick={() => void run("save")}>保存草稿</Button>}
      <Button disabled={blocked || (!draft && (!!invalid || !(guard || exit || hours)))} onClick={() => void run(review ? "apply":"preview")}>
        {review ? "批准并应用" : "审阅修改"}</Button>
    </footer>
  </div>;
}
