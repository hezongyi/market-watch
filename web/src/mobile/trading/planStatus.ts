export type StatusGroup = "attention" | "watch" | "ended";
export type StatusTone = "unknown" | "review" | "blocked" | "waiting" | "draft" | "protect" | "paused" | "ended";
type Definition = [StatusGroup, StatusTone, string, string, string];

// Shared by compact labels, status sheets and the offline glossary.
export const statuses = {
  quoteWait: ["watch", "waiting", "等待行情", "报价暂未更新，计划仍在值守。", "收到有效报价后自动重新核验。"],
  sessionWait: ["watch", "waiting", "等待开市", "当前交易时段已关闭。", "开市后自动重新核验持仓和行情。"],
  unstable: ["watch", "waiting", "连接波动", "值守数据暂时不可用，系统正在重试。", "等待连接和计划检查恢复。"],
  awaitingMarket: ["watch", "waiting", "等待行情核验", "行情数据暂不完整，系统正在自动重试。", "已有挂单仍可能成交，请勿重复下单。"],
  reconnecting: ["watch", "waiting", "正在重连", "系统正在尝试恢复值守，已有挂单仍可能成交。", "恢复后自动核验，请勿重复下单。"],
  recovering: ["watch", "blocked", "正在恢复", "值守暂时受阻，尚未完成恢复核验。", "系统会自动重试，长时间未恢复会按配置告警。"],
  paused_managed: ["watch", "protect", "管理持仓", "入场已暂停，持仓管理继续执行。", "查看当前持仓和保护规则。"],
  observing: [
    "watch",
    "waiting",
    "等待入场",
    "计划正在等待入场条件，尚未确认挂单或成交。",
    "查看入场条件和有效期，留意是否需要重新审阅。",
  ],
  pending: ["watch", "waiting", "已挂单", "券商已确认挂单。撤单确认前仍可能成交。", "等待成交或撤单确认。"],
  atCost: ["watch", "protect", "已平保", "已核实全部在管持仓的止损等于入场价。", "实际盈亏仍受费用和成交滑点影响。"],
  fixed_stop: ["watch", "protect", "固定止损", "券商已确认止损，未设置动态管理规则。", "未设置动态管理 · 查看持仓与止损"],
  managed: [
    "watch",
    "protect",
    "管理持仓",
    "已有持仓，OMS 按生效规则处理保护、加仓或平仓。",
    "查看下一步和止损覆盖情况。",
  ],
  queued: ["watch", "waiting", "指令待发送", "OMS 已登记指令，尚未发送到终端。", "等待执行条件满足，不要重复提交。"],
  receipt: ["watch", "waiting", "等待回执", "指令已发出，尚未收到明确结果。", "等待终端或券商确认，不要重复提交。"],
  unknown: [
    "attention",
    "unknown",
    "回执待核对",
    "已发出的交易指令结果未知，可能已经执行。",
    "核对原指令、券商订单和历史，勿重复提交。",
  ],
  positionConflict: [
    "attention",
    "review",
    "持仓待核对",
    "持仓、余量或止损与计划记录存在差异。",
    "核对券商持仓和止损。",
  ],
  reconcile: ["attention", "review", "待核对", "执行事实不完整或存在冲突。", "查看值守记录并核对券商订单。"],
  quality_review: [
    "attention",
    "review",
    "行情待核验",
    "入场依据存在需要确认的行情问题。",
    "查看缺失范围及补查结果，重新核验。",
  ],
  renewal: [
    "attention",
    "review",
    "管理已到期",
    "管理期限结束，仍有持仓，动态管理已停止。",
    "核对余仓和券商保护，决定是否延长管理。",
  ],
  stopped: [
    "attention",
    "paused",
    "管理已停止",
    "OMS 已停止动态管理，券商订单可能仍有效。",
    "核对持仓、挂单和保护，决定是否恢复。",
  ],
  paused: [
    "attention",
    "paused",
    "入场已暂停",
    "暂停新增入场，原有挂单仍可能成交。",
    "核对挂单，再决定是否恢复入场。",
  ],
  reapproval: [
    "attention",
    "review",
    "待重新审阅",
    "原挂单已撤销，原执行依据不再有效。",
    "调整计划并重新审阅，或取消入场。",
  ],
  rejected: [
    "attention",
    "blocked",
    "入场被拒",
    "本次入场未通过，仍有事项需要处理。",
    "查看拒绝原因，再决定如何处理。",
  ],
  unmanaged: [
    "attention",
    "draft",
    "待安排管理",
    "已有持仓，尚未安排后续管理规则。",
    "核对券商保护，决定是否添加管理规则。",
  ],
  candidate: ["attention", "draft", "修改待批准", "修改后的版本尚未生效。", "审阅本次变更，或撤回修改。"],
  unbound: ["attention", "draft", "待加入持仓", "已保存管理规则，还没有关联持仓。", "加入持仓后审阅并启动。"],
  draft: ["attention", "draft", "草稿", "已保存编辑内容，尚未获得执行授权。", "继续编辑并核验入场条件。"],
  review: ["attention", "draft", "待批准", "计划可供审阅，尚未获得执行授权。", "审阅规则和风险，决定是否批准。"],
  draftExpired: ["attention", "draft", "草稿已过期", "未批准的计划已超过有效期，没有发单。", "调整有效期或归档。"],
  start: ["attention", "draft", "待启动", "计划已获批准，尚未启动值守。", "核对启动条件并启动值守。"],
  interrupted: ["attention", "review", "值守受阻", "暂时无法确认计划能正常执行。", "查看连接、行情和执行记录。"],
  gap_review: ["attention", "review", "中断待核对", "值守曾中断，期间可能错过入场或保护动作。", "核对中断期间的行情和交易日志。"],
  unfinished: ["attention", "review", "结局待核对", "缺少正常完成的证据，或仍有执行异常。", "核对执行记录、持仓及平仓结果。"],
  closed: ["ended", "ended", "已平仓", "关联持仓已全部平仓，管理已结束。", "查看成交和复盘结果。"],
  opening_skipped: ["attention","review","开市未成交","开市价格或等待时间超出授权范围。","查看开市记录。"],
  unfilled: ["attention", "review", "到期未成交", "入场期限已过，未建立仓位。", "查看未触发原因。"],
  user_cancelled: ["ended", "ended", "已取消", "入场已经主动取消，未成交。", "查看取消记录。"],
  withdrawn: ["attention", "review", "已撤单", "券商挂单已撤销，未成交，请核对原因。", "查看撤单记录。"],
  user_stopped: ["ended", "ended", "主动停止", "用户结束了本次值守，未成交。", "查看停止记录。"],
  entry_refused: ["attention", "review", "券商拒绝", "券商已确认拒绝入场，请核对原因。", "查看拒绝原因。"],
  transferred: ["ended", "ended", "已转交", "管理权已转出，持仓可能仍在。", "查看接收计划和当前持仓。"],
  released: ["ended", "ended", "已解除托管", "本计划不再管理，持仓可能仍在券商端。", "核对券商持仓及止损止盈。"],
  ended: ["ended", "ended", "已结束", "计划已结束，缺少更具体的结局证据。", "查看值守记录。"],
} satisfies Record<string, Definition>;
export type StatusKey = keyof typeof statuses;
export function isStatusKey(key: string): key is StatusKey {
  return Object.hasOwn(statuses, key);
}

const oldOutcomes: Record<string, StatusKey> = {
  已平仓: "closed",
  "未触发 · 到期结束": "unfilled",
  "未成交 · 主动停止": "user_stopped",
  "未成交 · 主动取消": "user_cancelled",
  "未成交 · 挂单已撤销": "withdrawn",
  "未成交 · 券商拒绝": "entry_refused",
  已解除管理: "released",
  已转交: "transferred",
  已结束: "ended",
};
export function withdrawalLabel(reason?: string | null) {
  return reason === "manual" ? "主动撤单" : reason === "deadline" ? "到期撤单" : undefined;
}
type HistoryResult = { withdrawal_reason?: string | null; outcome_code?: string | null; outcome?: string; voided?: boolean; state?: string };
export function historyKey(item: HistoryResult) {
  const code = item.outcome_code ?? oldOutcomes[item.outcome ?? ""];
  return code && isStatusKey(code) && (code === "opening_skipped" || Object.values(oldOutcomes).includes(code)) ? code : undefined;
}
export function historyLabel(item: HistoryResult) {
  const key = historyKey(item);
  const partial = item.outcome_code === "partial" || item.outcome?.includes("已有平仓");
  const label = key
    ? statuses[key][2]
    : partial
      ? (item.state === "paused_entries" ? "入场已暂停 · " : "") + "已有平仓记录"
      : item.outcome;
  const reason = key === "withdrawn" && withdrawalLabel(item.withdrawal_reason);
  return [label, reason, item.voided && "已作废"].filter(Boolean).join(" · ") || undefined;
}

export const ruleDefinitions = {
  unset: ["未设置", "还没有配置此类规则。"],
  deferred: ["等待前置条件", "等待入场成交或其他前置动作。"],
  waiting: ["等待触发", "正在监控触发条件。"],
  executing: ["执行中", "已触发，正在处理本次动作。"],
  receipt: ["等待回执", "指令已发送，等待确认。"],
  succeeded: ["已执行", "本次动作已确认，重复规则仍可继续。"],
  completed: ["已完成", "这条规则不再有后续任务。"],
  paused: ["已暂停", "已主动暂停这条规则。"],
  interrupted: ["已中断", "因异常中断，请查看原因和恢复条件。"],
  skipped: ["已跳过", "本次未执行，请查看具体原因。"],
  expired: ["已失效", "已超过适用期限或条件不再适用。"],
  rejected: ["已拒绝", "本次指令已被拒绝。"],
  unverified: ["待核对", "结果或手数不明，请核对原指令。"],
};
export const ruleLabels: Record<string, string> = Object.fromEntries(
  Object.entries(ruleDefinitions).map(([k, [label]]) => [k, label]),
);
