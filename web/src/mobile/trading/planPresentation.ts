import { actions, planPhases, watchPhase, type Plan } from "./trading";

const reasons: Record<string, string> = {
  trading_management: "交易管理进程未就绪", mt4_continuation: "MT4 行情接续未就绪",
  CHECK_PENDING: "等待本计划下一次检查", QUOTE_STALE: "等待最新报价",
  ANALYSIS_INPUT_PENDING: "等待已确认的行情数据", SPREAD_LIMIT: "等待点差回落",
};

type Presentation = {
  group: "attention" | "watch" | "paused" | "ended";
  tone: "unknown" | "review" | "blocked" | "waiting" | "draft" | "protect" | "paused" | "ended";
  label: string; detail: string; risk?: string; at?: number;
};

export function planPresentation(p: Plan): Presentation {
  const { supervision: s, watch: w, broker_review: review, state, spec } = p;
  const status = s?.status;
  const reason = reasons[s?.reason || w?.waiting_for || ""];
  const next = s?.next_action || w?.next;
  const entry = spec.steps.find(step => step.intent.action === "open");
  const reference = entry?.intent.price ?? (!p.approved_version ? w?.entry : undefined);
  const unknown = p.commands.find(c => c.state === "unknown");
  const pending = status === "pending" || p.commands.some(c => ["accepted", "dispatched", "executing"].includes(c.state));
  if (unknown || status === "unknown" || w?.waiting_for === "RESULT_UNKNOWN" || s?.reason === "RESULT_UNKNOWN")
    return { group: "attention", tone: "unknown", label: "回执待核对", detail: (unknown ? actions[unknown.payload.action] : "指令") + "结果未知，请核对 MT4" };
  if (state === "released")
    return { group:"ended", tone:"ended", label:"已解除托管", detail:"券商止损与止盈保留" };
  if (state === "transferred")
    return { group:"ended", tone:"ended", label:"已转交", detail:"管理权已转出" };
  if (w?.status === "needs_review" || Object.keys(review?.quantity_difference || {}).length ||
      Object.keys(review?.protection_conflicts || {}).length || (review?.unresolved_commands?.length && !pending))
    return { group: "attention", tone: "review", label: "待核对", detail: "核对券商订单和保护" };
  if (status === "blocked" || status === "interrupted" || state === "blocked" || w?.status === "blocked")
    return { group: "attention", tone: "blocked", label: status === "interrupted" ? "值守中断" : "已阻塞", detail: reason || next || s?.reason || w?.reason || "检查值守状态" };
  if (pending)
    return { group: "watch", tone: "waiting", label: "等待回执", detail: s?.next_action || "等待券商确认" };
  if (["archived", "completed", "expired"].includes(state))
    return { group: "ended", tone: "ended", label: planPhases[state], detail: spec.title };
  if (state === "draft" || (p.approved_version != null && p.approved_version !== p.version))
    return { group: "attention", tone: "draft", label: "待批准", detail: reference ? "参考入场 " + reference : "审阅计划规则", risk: spec.max_account_risk_usd };
  if (state === "approved")
    return { group: "attention", tone: "draft", label: "待启用", detail: "已批准，等待启用" };
  if (["paused_entries", "paused", "stopped"].includes(state) || status === "paused")
    return { group: "paused", tone: "paused", label: planPhases[state] || "已暂停", detail: next || spec.title, at: w?.next_at };
  if (!["active", "expiring"].includes(state) || (status && !["watching", "waiting", "inactive"].includes(status)))
    return { group: "attention", tone: "blocked", label: "状态待确认", detail: next || spec.title };
  const managing = w?.filled || w?.status === "managing";
  return { group: "watch", tone: managing ? "protect" : "waiting",
    label: state === "expiring" ? planPhases[state] : watchPhase(p),
    detail: [reason, next].filter(Boolean).join(" · ") || spec.title, at: next && next === w?.next ? w?.next_at : undefined };
}
