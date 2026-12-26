import { displayTime as qualityTime } from "../displayTime";
import { actions, planPhases, watchPhase, type Plan } from "./trading";

export const reasons: Record<string, string> = {
  trading_management: "交易管理进程未就绪", mt4_continuation: "MT4 行情接续未就绪",
  MARKET_CLOSED:"等待开市后核验挂单条件", PENDING_EXPIRY_UNVERIFIED:"等待 MT4 确认挂单到期能力",
  CHECK_PENDING: "等待本计划下一次检查", QUOTE_STALE: "等待有效交易报价",
  EXECUTION_NOT_READY: "等待券商执行条件恢复", PENDING_DISTANCE: "等待满足挂单距离",
  CAPTURE_EVIDENCE_GAP: "行情观测有缺段，无法确认首次突破",
  ANALYSIS_INPUT_PENDING: "等待行情核验", SPREAD_LIMIT: "等待点差回落",
};

type Presentation = {
  group: "attention" | "watch" | "ended";
  tone: "unknown" | "review" | "blocked" | "waiting" | "draft" | "protect" | "paused" | "ended";
  label: string; detail: string; single?: boolean; risk?: string; at?: number;
};

// A filled entry is a historical fact. Only a complete broker snapshot proves it is still open.
export function singleEntryReceipt(p: Plan) {
  const steps=p.approved_spec?.steps;
  if (!p.approved_version || steps?.length!==1) return;
  const step=steps[0];
  if (step.condition?.capture || step.intent.action!=="open" || !["buy","sell"].includes(step.intent.order_type??"")) return;
  const fills=p.commands.filter(c=>c.step_id===step.id && c.state==="succeeded" && c.payload.action==="open");
  const order=fills.length===1 ? fills[0].result?.order : undefined;
  if (order && typeof order==="object" && "ticket" in order && typeof order.ticket==="string" && order.ticket)
    return {ticket:order.ticket,intent:step.intent};
}

export function canArchiveExpiredPlan(p: Plan, at = Date.now()) {
  const review = p.broker_review;
  return ["stopped", "expired"].includes(p.state) && p.version === p.approved_version &&
    !!p.approved_spec && (p.approved_spec.expires_at??Infinity) <= at && !!review?.complete &&
    !p.managed_positions?.length && !review.orders.length && !review.unresolved_commands.length &&
    !review.unmatched_tickets?.length && !Object.keys(review.quantity_difference).length &&
    !Object.keys(review.protection_conflicts).length;
}

export function isUnapprovedDraft(p: Plan) {
  return p.state === "draft" && p.approved_version == null && !p.commands.length;
}

export function isMarketEntryDraft(p: Plan) {
  const first = p.spec.steps[0];
  return isUnapprovedDraft(p) && !!first && !p.spec.attached && !Object.keys(p.spec.positions ?? {}).length &&
    !Object.keys(p.spec.external ?? {}).length && (p.spec.schema_version !== 2 || first.module === "entry") &&
    (!first.condition || first.condition.kind === "immediate") && first.intent.action === "open" &&
    ["buy", "sell"].includes(first.intent.order_type ?? "") && (!first.intent.sizing || first.intent.sizing === "fixed_lots_v1");
}

export function isDeferredEntryDraft(p: Plan) {
  if (!isUnapprovedDraft(p) || p.spec.attached || Object.keys(p.spec.positions ?? {}).length ||
      Object.keys(p.spec.external ?? {}).length) return false;
  const first = p.spec.steps[0];
  if (first?.intent.action !== "open") return false;
  if (p.spec.split_entry || first.condition?.signal || first.condition?.capture) return true;
  return p.spec.schema_version !== 2 ? !!first.condition?.capture :
    first.module === "entry" && (!first.condition || first.condition.kind === "immediate") &&
    /^(buy|sell)_(limit|stop)$/.test(first.intent.order_type ?? "");
}

export function isUnboundManagement(p: Plan) {
  return isUnapprovedDraft(p) && !!(p.spec.management_rules||p.spec.pending_scale) && !p.spec.steps.length;
}

export function draftDeadline(p: Plan) {
  if (isUnboundManagement(p)) return Infinity;
  return (isUnapprovedDraft(p) ? p.spec.entry_deadline ?? p.spec.expires_at : p.spec.expires_at)??Infinity;
}

const workflowLabels:Record<string,[Presentation["tone"],string,string]>={
  unknown:["unknown","回执待核对","核对原指令结果，勿重复操作"],
  reconcile:["review","待核对","核对券商订单、余量及保护"],
  reapproval:["review","已撤单 · 待重审","调整计划并重新审阅，或取消入场"],
  paused:["paused","已暂停","恢复值守或取消入场"],
  stopped:["paused","已停止","核对剩余责任或继续管理"],
  candidate:["draft","修改待批准","审阅本次变更"],
  start:["draft","待启动","已批准，等待启动值守"],
  queued:["waiting","待派发","等待执行条件"],
  receipt:["waiting","等待回执","等待券商确认"],
  pending:["waiting","已挂单","等待成交或撤单确认"],
  unmanaged:["protect","待安排管理","添加管理规则或仅保留券商保护"],
  rejected:["blocked","入场被拒","查看拒绝原因"],
  unbound:["draft","待加入持仓","加入持仓后可审阅并启用"],
  managed:["protect","正在管理","等待管理条件"],
  observing:["waiting","正在值守","等待入场条件"],
  renewal:["review","管理已到期","核对余仓并继续管理"],
  entry_refused:["ended","券商拒绝","未成交 · 查看拒绝原因"],
  user_stopped:["ended","已停止","未成交 · 已主动停止值守"],
  user_cancelled:["ended","已取消","未成交 · 已取消本次入场"],
  expired:["ended","已到期","查看到期结果"],
  released:["ended","已解除托管","券商持仓保留"],
  transferred:["ended","已转交","查看接收计划"],
  completed:["ended","已完成","查看复盘"],
};

export function managedAction(p:Plan) {
  const w=p.workflow;
  if(!w || w.phase!=="managed")return;
  const first=w.next[0];
  if(!first || first.reason || !first.condition.threshold)return;
  const c=first.condition;
  if(first.action==="modify" && first.sl_policy==="entry_break_even_v1" && first.count===1 &&
      c.source==="mt4_r_v1" && c.kind==="at_or_above"){
    const guards=w.next.filter(n=>n.count===1 && n.action===first.action && n.sl_policy===first.sl_policy &&
      n.condition.source===c.source && n.condition.kind===c.kind && n.condition.threshold===c.threshold && !n.reason);
    if(guards.length>1 && guards.every(n=>n.reference) && new Set(guards.map(n=>n.reference)).size===guards.length)
      return `${guards.length} 笔分别到 ${c.threshold}R 后保本`;
    const level=first.trigger_price?.replace(/(\.\d{5})0+$/,"$1");
    return `到 ${c.threshold}R${level ? "（"+level+"）" : ""} 后保本`;
  }
  if(first.action==="close" && first.close_remaining && first.count && c.source==="mt4_exit_v1" &&
      (c.kind==="at_or_above" || c.kind==="at_or_below")){
    const exits=w.next.filter(n=>n.action==="close" && n.close_remaining && n.count && !n.reason &&
      n.condition.source===c.source && n.condition.kind===c.kind && n.condition.threshold===c.threshold);
    const distinct=exits.every(n=>n.count===1 && n.reference) &&
      new Set(exits.map(n=>n.reference)).size===exits.length;
    const targets=distinct ? exits : [first];
    const count=distinct ? targets.length : first.count;
    const lots=targets.every(n=>n.remaining!=null) ?
      "共 "+Number(targets.reduce((v,n)=>v+Number(n.remaining),0).toFixed(10))+" 手" : "余量待核对";
    return `到 ${c.threshold} 或${c.kind==="at_or_above"?"以上":"以下"}，平清 ${count} 笔，${lots}`;
  }
}

export function planPresentation(p:Plan):Presentation {
  if(isUnapprovedDraft(p) && p.spec.entry_draft_v1) return {
    group:"attention",tone:"draft",label:"草稿",detail:"继续编辑并核验入场条件",
  };
  const base=legacyPresentation(p);
  const w=p.workflow;
  if(!w)return base;
  const group=w.group==="processing"?"attention":w.group==="watching"?"watch":"ended";
  if(w.quality){
    const q=w.quality;
    const detail=[q.message,q.bar_start && "涉及 "+qualityTime(q.bar_start,true),q.checked_at && "上次核验 "+qualityTime(q.checked_at,true),q.next_check && "再检查 "+qualityTime(q.next_check,true),q.repair && ({queued:"补查排队中",updated:"补查收到数据，等待核验",unavailable:"补查来源暂不可用",skipped:"补查已取消",claimed:"正在补查",busy:"等待补查",terminal_only:"等待原终端补齐",outside_window:"超出补查范围",limited:"补查已达上限",unconfirmed:"补查未确认"} as Record<string,string>)[q.repair]].filter(Boolean).join(" · ");
    return {...base,group,label:group==="ended"?"已结束":q.requires_review?"待核验":"确认行情中",detail};
  }
  const labels=workflowLabels[w.phase];
  if(!labels)return {...base,group};
  const [tone,label,defaultText]=labels;
  let detail=defaultText;
  if(w.phase==="observing") detail=reasons[w.reason_code] || p.approved_entry_summary?.text || (!w.last_checked_at?"等待首次检查":defaultText);
  if(w.phase==="renewal") detail=`仍有 ${w.positions} 笔持仓 · 动态管理已停止`;
  if(w.phase==="managed"){
    detail=managedAction(p) || p.watch?.next || (w.remaining == null
      ? `管理 ${w.positions} 笔 · 余量待核对` : `管理 ${w.positions} 笔 · 余 ${Number(w.remaining)} 手`);
  }
  if(w.phase==="rejected" && base.tone==="blocked") detail=base.detail;
  return {group,tone,label,detail,at:w.ended_at??undefined};
}

function legacyPresentation(p: Plan): Presentation {
  const { supervision: s, watch: w, broker_review: review, state, spec } = p;
  const status = s?.status;
  const reason = reasons[s?.reason || w?.waiting_for || ""];
  const next = s?.next_action || w?.next;
  const entry = spec.steps.find(step => step.intent.action === "open");
  const reference = entry?.intent.price ?? (!p.approved_version ? w?.entry : undefined);
  const unknown = p.commands.find(c => c.state === "unknown");
  const pending = status === "pending" || p.commands.some(c =>
    ["dispatched", "executing"].includes(c.state) || (c.state === "accepted" && !(p.entry_preparation && status === "waiting")));
  const failedEntry = p.commands.find(c => c.payload.action === "open" && c.state === "rejected");
  if (unknown || status === "unknown" || w?.waiting_for === "RESULT_UNKNOWN" || s?.reason === "RESULT_UNKNOWN")
    return { group: "attention", tone: "unknown", label: "回执待核对", detail: (unknown ? actions[unknown.payload.action] : "指令") + "结果未知，请核对 MT4" };
  if (state === "archived")
    return { group: "ended", tone: "ended", label: planPhases[state], detail: spec.title };
  if (state === "released")
    return { group:"ended", tone:"ended", label:"已解除托管", detail:"券商止损与止盈保留" };
  if (state === "transferred")
    return { group:"ended", tone:"ended", label:"已转交", detail:"管理权已转出" };
  if (isUnboundManagement(p))
    return { group:"attention", tone:"draft", label:"待加入持仓", detail:"加入持仓后可审阅并启用" };
  if (!pending && isUnapprovedDraft(p) && draftDeadline(p) <= Date.now())
    return { group: "attention", tone: "ended", label: "草稿已过期", detail: "未发单 · 可归档" };
  if (!pending && state === "stopped" && canArchiveExpiredPlan(p))
    return { group: "ended", tone: "ended", label: "已到期", detail: "无关联持仓或挂单 · 可归档" };
  if (!pending && !review && state === "stopped" && p.approved_spec && (p.approved_spec.expires_at??Infinity) <= Date.now())
    return { group: "ended", tone: "ended", label: "已到期", detail: "查看执行结果" };
  if (s?.reason === "BROKER_ACTION_BLOCKED")
    return { group: "attention", tone: "review", label: "券商操作受阻", detail: "核对计划关联的持仓或到期待撤挂单" };
  if (w?.status === "needs_review" || Object.keys(review?.quantity_difference || {}).length ||
      Object.keys(review?.protection_conflicts || {}).length || (review?.unresolved_commands?.length && !pending))
    return { group: "attention", tone: "review", label: "待核对", detail: reasons[w?.reason || ""] || "核对券商订单和保护" };
  const split = p.split_entries;
  if (split?.some(leg => leg.state === "needs_review"))
    return { group: "attention", tone: "review", label: "拆票待核对", detail: "查看各张票的券商状态" };
  if (["active", "paused_entries"].includes(state) && split?.[0].state === "filled"
      && ["rejected", "expired", "skipped", "cancelled"].includes(split[1]?.state))
    return { group: "attention", tone: "review", label: "仅首张票成交", detail: "已成交仓位按批准规则管理，可查看余量未入场原因" };
  if (failedEntry && !review?.orders.length && !p.managed_positions?.length &&
      (state === "stopped" || state === "active")) {
    const code = String(failedEntry.result?.code || "");
    const reason = code === "DEVIATION_LIMIT" ? "行情偏离超过批准范围"
      : code === "SPREAD_LIMIT" ? "点差超过上限"
      : code === "RISK_LIMIT" ? "风险超过单笔上限"
      : code === "ACCOUNT_RISK_LIMIT" ? "风险超过账户上限"
      : code === "PENDING_DISTANCE" ? "挂单价格距现价过近" : "";
    return { group: "attention", tone: "blocked", label: "入场被拒", detail: reason || code || "请核对执行记录" };
  }
  if (status === "blocked" || status === "interrupted" || state === "blocked" || w?.status === "blocked")
    return { group: "attention", tone: "blocked", label: status === "interrupted" ? "值守中断" : "已阻塞", detail: reason || next || s?.reason || w?.reason || "检查值守状态" };
  if (pending)
    return { group: "watch", tone: "waiting", label: "等待回执", detail: s?.next_action || "等待券商确认" };
  const receipt=singleEntryReceipt(p);
  if (receipt && p.version===p.approved_version && ["approved","active","expired"].includes(state)) {
    const current=review?.orders[0];
    if (review && (!review.complete || review.orders.length!==1 || current?.status!=="position" ||
        current.ticket!==receipt.ticket || current.symbol!==receipt.intent.symbol || current.order_type!==receipt.intent.order_type ||
        !(Number(current.sl)>0) || !Number.isFinite(Number(current.sl)))) {
      if (review.complete && !current && review.history.some(o=>o.ticket===receipt.ticket && o.status==="closed"))
        return {group:"ended",tone:"ended",label:"入场已完成",detail:"券商已记录平仓"};
      return {group:"attention",tone:"review",label:"入场已成交",detail:"请核对当前持仓和止损"};
    }
    return {group:"attention",tone:"protect",label:state==="expired"?"管理已到期":"入场已完成",
      detail:review?"仅券商止损":"已成交 · 查看持仓与保护",single:!!review};
  }
  if (state==="expired" && review?.complete && review.orders.some(o=>o.status==="position"))
    return {group:"attention",tone:"review",label:"管理已到期",detail:"仍有持仓，请核对券商止损和后续管理"};
  if (["completed", "expired"].includes(state)) {
    const reason = w?.reason;
    const notFilled = reason === "entry_cancelled" || reason === "entry_expired";
    return { group: "ended", tone: "ended", label: notFilled ? "未成交" : planPhases[state],
      detail: notFilled ? (reason === "entry_cancelled" ? "挂单已撤销 · 未成交" : "未触发 · 到期结束") : spec.title };
  }
  if (state === "draft" || (p.approved_version != null && p.approved_version !== p.version))
    return { group: "attention", tone: "draft", label: "待批准", detail: p.entry_summary?.text ?? (reference ? "参考入场 " + reference : "审阅计划规则"), risk: spec.max_account_risk_usd };
  if (state === "approved")
    return { group: "attention", tone: "draft", label: "待启用", detail: "已批准，等待启用" };
  if (state === "stopped")
    return { group: "attention", tone: "paused", label: planPhases[state] || "已停止", detail: next || spec.title, at: w?.next_at };
  if (["paused_entries", "paused"].includes(state) || status === "paused")
    return { group: "watch", tone: "paused", label: planPhases[state] || "已暂停", detail: next || spec.title, at: w?.next_at };
  if (!["active", "expiring"].includes(state) || (status && !["watching", "waiting", "inactive"].includes(status)))
    return { group: "attention", tone: "blocked", label: "状态待确认", detail: next || spec.title };
  if (w?.status === "pending_entry")
    return { group: "watch", tone: "waiting", label: "等待挂单",
      detail: w.next || `等待挂单成交 · #${w.ticket ?? ""}`, at: w.expires_at };
  const managing = w?.filled || w?.status === "managing";
  return { group: "watch", tone: managing ? "protect" : "waiting",
    label: state === "expiring" ? planPhases[state] : watchPhase(p),
    detail: [reason, next].filter(Boolean).join(" · ") || spec.title, at: next && next === w?.next ? w?.next_at : undefined };
}
