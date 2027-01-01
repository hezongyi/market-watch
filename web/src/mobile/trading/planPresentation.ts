import { pendingSide } from "./opening";
import {
  ruleLabels,
  withdrawalLabel,
  statuses,
  isStatusKey,
  type StatusKey,
  type StatusTone,
  type StatusGroup,
} from "./planStatus";
import { displayTime as qualityTime } from "../displayTime";
import { actions, type Account, type Plan, type Step, type Workflow } from "./trading";

export const reasons: Record<string, string> = {
  BRIDGE_OFFLINE: "交易桥接未连接",
  ACCOUNT_DISABLED: "账户执行已关闭",
  EA_ONLINE: "MT4 交易程序离线",
  BROKER_ONLINE: "券商连接中断",
  TRADING_ALLOWED: "终端暂不允许交易",
  SNAPSHOT_STALE: "券商快照待刷新",
  SNAPSHOT_ERRORS: "券商快照异常",
  COMPLETE: "券商快照不完整",
  ENTRY_DEADLINE: "入场已到期，等待核对",
  MANAGEMENT_DUE: "管理已到期，等待核对",
  trading_management: "交易管理进程未就绪",
  mt4_continuation: "MT4 行情接续未就绪",
  OPENING_WAIT:"等待开市报价稳定并核对入场边界",
  MARKET_CLOSED: "等待开市后核验挂单条件",
  TREND_WINDOW_SHORT: "模拟挂单按整分钟到期，首次挂单或重挂时须剩余超过十分钟",
  PENDING_EXPIRY_UNVERIFIED: "等待 MT4 确认挂单到期能力",
  CHECK_PENDING: "等待本计划下一次检查",
  QUOTE_STALE: "等待有效报价",
  EXECUTION_NOT_READY: "等待券商执行条件恢复",
  PENDING_DISTANCE: "等待满足挂单距离",
  CAPTURE_EVIDENCE_GAP: "行情观测有缺段，无法确认首次突破",
  ANALYSIS_INPUT_PENDING: "等待行情核验",
  SPREAD_LIMIT: "等待点差回落",
};

type Presentation = {
  key: StatusKey;
  note?: string;
  market?: string;
  volume?: string;
  group: StatusGroup;
  tone: StatusTone;
  label: string;
  detail: string;
  single?: boolean;
  risk?: string;
  at?: number;
};

// A filled entry is a historical fact. Only a complete broker snapshot proves it is still open.
export function singleEntryReceipt(p: Plan) {
  const steps = p.approved_spec?.steps;
  if (!p.approved_version || steps?.length !== 1) return;
  const step = steps[0];
  if (
    step.condition?.capture ||
    step.intent.action !== "open" ||
    !["buy", "sell"].includes(step.intent.order_type ?? "")
  )
    return;
  const fills = p.commands.filter(
    (c) => c.step_id === step.id && c.state === "succeeded" && c.payload.action === "open",
  );
  const order = fills.length === 1 ? fills[0].result?.order : undefined;
  if (order && typeof order === "object" && "ticket" in order && typeof order.ticket === "string" && order.ticket)
    return { ticket: order.ticket, intent: step.intent };
}

export function canArchiveExpiredPlan(p: Plan, at = Date.now()) {
  const review = p.broker_review;
  return (
    ["stopped", "expired"].includes(p.state) &&
    p.version === p.approved_version &&
    !!p.approved_spec &&
    (p.approved_spec.expires_at ?? Infinity) <= at &&
    !!review?.complete &&
    !p.managed_positions?.length &&
    !review.orders.length &&
    !review.unresolved_commands.length &&
    !review.unmatched_tickets?.length &&
    !Object.keys(review.quantity_difference).length &&
    !Object.keys(review.protection_conflicts).length
  );
}

export function isUnapprovedDraft(p: Plan) {
  return p.state === "draft" && p.approved_version == null && !p.commands.length;
}

export function isMarketEntryDraft(p: Plan) {
  const first = p.spec.steps[0];
  return (
    isUnapprovedDraft(p) &&
    !!first &&
    !p.spec.attached &&
    !Object.keys(p.spec.positions ?? {}).length &&
    !Object.keys(p.spec.external ?? {}).length &&
    (p.spec.schema_version !== 2 || first.module === "entry") &&
    (!first.condition || first.condition.kind === "immediate") &&
    first.intent.action === "open" &&
    ["buy", "sell"].includes(first.intent.order_type ?? "") &&
    (!first.intent.sizing || first.intent.sizing === "fixed_lots_v1")
  );
}

export function isDeferredEntryDraft(p: Plan) {
  if (
    !isUnapprovedDraft(p) ||
    p.spec.attached ||
    Object.keys(p.spec.positions ?? {}).length ||
    Object.keys(p.spec.external ?? {}).length
  )
    return false;
  const first = p.spec.steps[0];
  if (first?.intent.action !== "open") return false;
  if (p.spec.split_entry || first.condition?.signal || first.condition?.capture) return true;
  return p.spec.schema_version !== 2
    ? !!first.condition?.capture
    : first.module === "entry" &&
        (!first.condition || first.condition.kind === "immediate") &&
        /^(buy|sell)_(limit|stop)$/.test(first.intent.order_type ?? "");
}

export function isUnboundManagement(p: Plan) {
  return isUnapprovedDraft(p) && !!(p.spec.management_rules || p.spec.pending_scale) && !p.spec.steps.length;
}

export function draftDeadline(p: Plan) {
  if (isUnboundManagement(p)) return Infinity;
  const managing = !!p.approved_version && p.spec.schema_version === 2 &&
    (!!p.workflow?.positions || p.broker_review?.orders.some(o => o.status === "position"));
  return (!managing ? (p.spec.entry_deadline ?? p.spec.expires_at) : p.spec.expires_at) ?? Infinity;
}

type Next = Workflow["next"][number];

export function scaleControl(w: Workflow | undefined, rule?: string) {
  return w?.add_control || (rule && w?.add_rules?.[rule]);
}

export function scaleStatus(plan: Plan, step: Step) {
  const control = scaleControl(plan.workflow, step.rule_id);
  const fact = plan.conditions?.find((c) => c.version === plan.approved_version && c.step_id === step.id)?.evidence;
  if (fact?.status === "needs_review") return ruleLabels.unverified;
  if (fact?.status === "canceling") return "撤单待确认";
  if (fact?.pending || fact?.status === "pending") return "已挂单";
  if (fact?.stopped || control === "stop_add" || fact?.status === "stopped") return "已停止";
  if (control || fact?.status === "paused") return ruleLabels.paused;
  if (fact?.status === "submitted") return ruleLabels.executing;
  if (fact?.status === "waiting_break_even" || fact?.status === "waiting_entry") return ruleLabels.deferred;
  if (fact?.status === "completed") return ruleLabels.completed;
  if (["observing", "waiting", "ready"].includes(fact?.status ?? "") && plan.workflow?.managing)
    return ruleLabels.waiting;
  return "已设置";
}

function describeNext(n: Next, p: Plan) {
  const c = n.condition;
  const scale = c.scale;
  if (scale) {
    if (scale.once)
      return scale.once.timeframe + " 回撤" + (scale.once.confirmation === "close" ? "收盘确认" : "突破") + "后加仓";
    if (scale.daily === "limit") return "每日实体回撤 × " + scale.fraction + " 挂限价单加仓";
    if (scale.daily) return "每日突破 + " + scale.offset + " ATR14 挂单加仓";
    if (scale.repeat) return scale.repeat + " 回撤反转收盘确认后加仓";
  }
  const config = c.managed_exit;
  const stop = config?.protection;
  const line = config?.boundary;
  const frame = config?.candle?.timeframe;
  const direction = c.kind === "at_or_above" ? "≥" : c.kind === "at_or_below" ? "≤" : "";
  const level = c.threshold && direction ? direction + " " + c.threshold + (c.source === "mt4_r_v1" ? "R" : "") : "";
  let trigger = level;
  if (line) {
    const basis = line.basis === "trend" ? "趋势线" : line.basis === "sma9_v1" ? "SMA9" : line.price;
    const armed =
      n.step_id && p.rules?.some((r) => r.step_id === n.step_id && r.boundary?.armed && !r.boundary.expired);
    const mode = { touch: "触及", cross: "穿越", close: "收盘确认", retest: armed ? "等待回踩" : "收盘确认后回踩" }[
      line.confirmation
    ];
    trigger = [frame, basis, line.direction === "above" ? "向上" : "向下", mode].filter(Boolean).join(" ");
  } else if (stop) {
    const start =
      stop.start === "immediate"
        ? ""
        : c.threshold &&
          { above: "价格 ≥ ", below: "价格 ≤ ", r: "达到 " }[stop.start] +
            c.threshold +
            (stop.start === "r" ? "R" : "");
    if ((stop.mode === "distance" && !stop.distance) || (stop.mode === "lock" && !stop.lock_r)) return;
    const move = {
      cost: "推保本",
      lock: "锁定 " + stop.lock_r + "R",
      distance: "跟踪价差 " + stop.distance,
      candle: [frame, "收盘跟踪止损", stop.atr && stop.atr + " × ATR"].filter(Boolean).join(" "),
    }[stop.mode];
    return [start, move].filter(Boolean).join(" · ");
  } else if (config?.drawdown_r) trigger = "盈利回撤 " + config.drawdown_r + "R";
  else if (config?.execute_at) trigger = qualityTime(config.execute_at, true);
  else if (config?.after_bars) trigger = [frame, "成交后第 " + config.after_bars + " 根收盘"].filter(Boolean).join(" ");
  else if (c.kind === "line_above" || c.kind === "line_below")
    trigger = [frame, "收盘在趋势线" + (c.kind === "line_above" ? "上方" : "下方")].filter(Boolean).join(" ");
  else if (c.threshold && (c.kind === "close_above" || c.kind === "close_below"))
    trigger = [frame, "收盘价", c.kind === "close_above" ? "≥" : "≤", c.threshold].filter(Boolean).join(" ");
  else if (c.kind === "net_profit" && c.threshold) trigger = "整组净浮盈 ≥ " + c.threshold;
  else if (c.kind === "trail_after_r" && c.threshold) return "达到 " + c.threshold + "R 后跟踪止损";
  if (!trigger) return;
  const action =
    n.action === "close"
      ? n.close_remaining
        ? "平余仓"
        : n.fraction
          ? "平原仓 " + (n.fraction.includes("/") ? n.fraction : Number((Number(n.fraction) * 100).toFixed(6)) + "%")
          : n.lots
            ? "平 " + n.lots + " 手"
            : "分批平仓"
      : n.action === "modify"
        ? "调整止损"
        : n.module === "add"
          ? "加仓"
          : undefined;
  if (action) return trigger + " · " + action;
}

export function managedAction(p: Plan) {
  const w = p.workflow;
  if (!w?.next?.length || (w.phase !== "managed" && !w.managing)) return;
  const groups = new Map<string, Next[]>();
  for (const n of w.next) {
    if (!n.condition || n.reason || n.module === "entry") continue;
    if ((n.module === "add" || n.condition.scale) && scaleControl(w, n.rule_id)) continue;
    const key = JSON.stringify([n.module, n.action, n.condition, n.sl_policy, n.close_remaining, n.fraction, n.lots]);
    const group = groups.get(key) ?? [];
    group.push(n);
    groups.set(key, group);
  }
  const summaries: string[] = [];
  for (const next of groups.values()) {
    const precise = sharedAction(next);
    const text = precise || describeNext(next[0], p);
    if (text) summaries.push(!precise && next.length > 1 ? next.length + " 项分别 " + text : text);
  }
  if (summaries.length)
    return summaries.slice(0, 2).join("；") + (summaries.length > 2 ? " · 另有 " + (summaries.length - 2) + " 项" : "");
}

function sharedAction(next: Next[]) {
  const first = next[0];
  if (!first || first.reason || !first.condition.threshold) return;
  const c = first.condition;
  if (
    first.action === "modify" &&
    first.sl_policy === "entry_break_even_v1" &&
    first.count === 1 &&
    c.source === "mt4_r_v1" &&
    c.kind === "at_or_above"
  ) {
    const guards = next.filter(
      (n) =>
        n.count === 1 &&
        n.action === first.action &&
        n.sl_policy === first.sl_policy &&
        n.condition.source === c.source &&
        n.condition.kind === c.kind &&
        n.condition.threshold === c.threshold &&
        !n.reason,
    );
    if (
      guards.length > 1 &&
      guards.every((n) => n.reference) &&
      new Set(guards.map((n) => n.reference)).size === guards.length
    )
      return `${guards.length} 笔分别到 ${c.threshold}R 后保本`;
    const level = first.trigger_price?.replace(/(\.\d{5})0+$/, "$1");
    return `到 ${c.threshold}R${level ? "（" + level + "）" : ""} 后保本`;
  }
  if (
    first.action === "close" &&
    first.close_remaining &&
    first.count &&
    c.source === "mt4_exit_v1" &&
    (c.kind === "at_or_above" || c.kind === "at_or_below")
  ) {
    const exits = next.filter(
      (n) =>
        n.action === "close" &&
        n.close_remaining &&
        n.count &&
        !n.reason &&
        n.condition.source === c.source &&
        n.condition.kind === c.kind &&
        n.condition.threshold === c.threshold,
    );
    const distinct =
      exits.every((n) => n.count === 1 && n.reference) && new Set(exits.map((n) => n.reference)).size === exits.length;
    const targets = distinct ? exits : [first];
    const count = distinct ? targets.length : first.count;
    const lots = targets.every((n) => n.remaining != null)
      ? "共 " + Number(targets.reduce((v, n) => v + Number(n.remaining), 0).toFixed(10)) + " 手"
      : "余量待核对";
    return `到 ${c.threshold} 或${c.kind === "at_or_above" ? "以上" : "以下"}，平清 ${count} 笔，${lots}`;
  }
}

function present(key: StatusKey, detail?: string): Presentation {
  const [group, tone, label, meaning, action] = statuses[key];
  return { key, group, tone, label, detail: detail || (group === "ended" ? meaning : action) };
}

export function versionNote(p: Plan) {
  const w = p.workflow;
  if (!p.approved_version || p.approved_version === p.version || (w && !w.candidate_version)) return;
  const active = w?.running && w.active_version === p.approved_version;
  const old = active ? (w?.managing ? "仍在管理" : "仍在值守") : "";
  const expired = draftDeadline(p) <= Date.now();
  return (
    "v" +
    p.version +
    (expired ? " 草稿已过期" : " 待批准") +
    " · " +
    (old ? "v" + p.approved_version + " " + old : "当前批准版本 v" + p.approved_version)
  );
}

export function minuteWarning(w?: Plan["workflow"]) {
  const m = w?.minute_backlog;
  if (!m) return;
  const label = m.used >= m.limit ? "分钟缓存已满" : "分钟行情积压";
  return label + " · " + m.used + "/" + m.limit + " 条，正在自动核对";
}

function atEntryPrice(w: Workflow) {
  const orders = w.watch_orders;
  return w.phase === "managed" && w.watch_reliable && w.freshness === "fresh" && !w.position_conflict &&
    w.positions > 0 && !w.pending && !w.in_flight?.length && !w.next?.length &&
    orders?.length === w.positions && new Set(orders.map(o => o.ticket)).size === w.positions &&
    orders.every(o => o.status === "position" && Number(o.open_price) > 0 && Number(o.open_price) === Number(o.sl));
}

function marketNote(w: Workflow, account?: Account) {
  if (w.reason_code === "MARKET_CLOSED") return "休市中";
  if (["QUOTE_STALE", "FX_QUOTE_STALE"].includes(w.reason_code)) return "等待行情";
  if (!account || !w.watch_reliable || !w.watch_orders?.length) return;
  const symbols = new Set(w.watch_orders.map(o => o.symbol));
  if (symbols.size !== 1) return;
  const symbol = w.watch_orders[0].symbol;
  const session = account.watch_health?.market?.states[symbol];
  const now = Date.now();
  if (session?.phase === "closed" && session.until && session.until > now) return "休市中";
  const stamp = account.snapshot.quotes?.[symbol]?.observed_at;
  if (stamp && now - stamp > 25_000) return "报价未更新";
}

export function planPresentation(p: Plan, account?: Account): Presentation {
  const w = p.workflow;
  const base = legacyPresentation(p);
  const group = w ? (w.group === "watching" ? "watch" : w.group === "ended" ? "ended" : "attention") : base.group;
  const phase = w?.phase;
  const q = w?.quality;
  const draft = isUnapprovedDraft(p);
  const expiry = draft && draftDeadline(p) <= Date.now();
  let key: StatusKey;
  if (phase === "unknown" || base.tone === "unknown")
    return present("unknown", base.tone === "unknown" ? base.detail : undefined);
  if (w && !["processing", "watching", "ended"].includes(w.group))
    return present("reconcile", "分组待确认，数量暂不完整");
  const quoteWait = w && group === "watch" && ["unstable", "recovering", "reconnecting"].includes(w.phase) &&
    ["QUOTE_STALE", "FX_QUOTE_STALE"].includes(w.reason_code);
  const managingWait = quoteWait && w.managing && w.positions > 0 && !w.position_conflict;
  if (quoteWait && !managingWait)
    return present("quoteWait", w.touch_progress?.pending ? "等待有效报价，已有挂单仍可能成交" : undefined);
  if (w && group === "watch" && phase === "managed" && !w.positions && w.reason_code === "MARKET_CLOSED")
    return present("sessionWait");
  if (w && group === "watch" && w.reason_code === "ANALYSIS_INPUT_PENDING" &&
      ["unstable", "recovering", "reconnecting"].includes(phase ?? "")) {
    const progress = w.touch_progress;
    const detail = Number(progress?.pending) > 0 ? "已挂单，行情核验期间仍可能成交"
      : p.commands?.length === 0 ? "尚未提交挂单，行情核验通过后自动重试" : "行情核验中，请核对逐票进度";
    return present("awaitingMarket", detail);
  }
  if (!managingWait && w && group==="watch" && (phase==="reconnecting"||w.reconnecting))
    return {...present("reconnecting","连接中断，正在重连"), group, at:w.touch_progress?.verified_at??undefined};
  if (managingWait) key = "managed";
  else if (w && group === "watch" && atEntryPrice(w)) key = "atCost";
  else if (phase === "reconcile")
    key = w?.position_conflict || base.key === "positionConflict" ? "positionConflict" : "reconcile";
  else if (w && group === "attention" && phase !== "renewal" && phase !== "gap_review" &&
           phase !== "quality_review" && ["completed", "expired", "released", "transferred"].includes(p.state)) {
    const code = w.outcome_code;
    key = code && isStatusKey(code) && statuses[code][0] === "attention" ? code : "unfinished";
  }
  else if (w && group === "ended") {
    const code = w.outcome_code ?? (phase === "completed" ? "closed" : phase);
    key = code && isStatusKey(code) && statuses[code][0] === "ended" ? code : "ended";
  } else if (draft && isUnboundManagement(p)) key = "unbound";
  else if (expiry) key = "draftExpired";
  else if (draft && p.spec.entry_draft_v1) key = "draft";
  else if (!w) return base.group === "ended" && p.state !== "archived" ? present("unfinished") : base;
  else if (
    phase === "candidate" &&
    w.managing &&
    w.running &&
    w.active_version === p.approved_version &&
    w.positions > 0
  )
    key = "managed";
  else if (group === "watch" && w.managing && w.positions > 0 && ["queued", "receipt", "pending"].includes(w.phase))
    key = "managed";
  else if (
    group === "watch" &&
    w.pending > 0 &&
    ["queued", "receipt"].includes(w.phase) &&
    p.commands.some((c) => w.in_flight?.includes(c.id) && ["modify", "cancel"].includes(c.payload.action))
  )
    key = "pending";
  else if (phase && isStatusKey(phase) && statuses[phase][0] === group) key = phase;
  else key = "reconcile";

  const view = present(key);
  if (!w) return view;
  view.group = group;
  view.at = w.ended_at ?? undefined;
  if (group === "ended") {
    if (key === "withdrawn") view.note = withdrawalLabel(w.withdrawal_reason);
    return view;
  }
  if (key === "recovering" && w.watch_gap?.recovered_at) view.detail = "连接已恢复，等待计划重新评估";
  if (key === "interrupted") {
    view.detail = reasons[w.reason_code] || "值守受阻，请核对执行记录（" + w.reason_code + "）";
  }
  if (key === "withdrawn") view.note = withdrawalLabel(w.withdrawal_reason);
  const notes: string[] = [];
  const progress = phase === "queued" ? "指令待发送" : phase === "receipt" ? "等待回执" : undefined;
  const commands = p.commands.filter((c) => w.in_flight?.includes(c.id));
  if (progress) {
    const groups = new Map<string, number>();
    for (const cmd of commands) {
      const action = cmd.payload.action;
      const title = action === "open" && w.managing ? "加仓" : actions[action] || "交易指令";
      const phase =
        cmd.state === "accepted"
          ? "指令待发送"
          : ["dispatched", "executing"].includes(cmd.state)
            ? "等待回执"
            : progress;
      const label = title + " · " + phase;
      groups.set(label, (groups.get(label) ?? 0) + 1);
    }
    const details = Array.from(groups, ([title, count]) => (count > 1 ? count + " 笔" + title : title));
    const missing = (w.in_flight?.length ?? 0) - commands.length;
    if (missing > 0) details.push(missing + " 笔指令 · " + progress);
    view.detail = details.join("；") || progress;
  } else if (key === "observing") {
    const entry = p.approved_spec?.steps.find((s) => s.intent.action === "open")?.intent;
    const kind = entry?.order_type && pendingSide[entry.order_type];
    const pending = entry?.price && kind ? "待挂 " + kind + " · " + entry.price : undefined;
    const clock=p.entry_preparation?.opening;
    const moment=Date.now();
    const recovery=clock?.deadline && !clock.terminal && !clock.ordinary && moment<clock.deadline ?
      clock.window && clock.start ?
        (moment>=clock.window?"开市窗口已结束，正在核对":
        qualityTime(clock.start,true)+" 已恢复 · "+(p.supervision?.reason==="SPREAD_LIMIT"?"等待点差收窄":clock.branch==="retest"?"等待回踩挂单":pending||"核验入场条件")+" · "+qualityTime(clock.window,true)+" 前有效")
      :clock.candidate?"已收到首笔报价，等待确认":
        "等待恢复交易 · "+(clock.expected && moment<clock.expected?"预计 "+qualityTime(clock.expected,true):"尚未开始计时，最晚等到 "+qualityTime(clock.deadline,true))
      :undefined;
    view.detail =
      recovery ||
      p.approved_entry_summary?.text ||
      pending ||
      p.watch?.next ||
      (!w.last_checked_at ? "等待首次检查" : "等待入场条件");
  } else if (key === "managed" || key === "paused_managed") {
    view.detail =
      phase === "pending" ? "已有挂单，等待成交或撤单确认" : managedAction(p) || p.watch?.next || "等待管理条件";
  } else if (key === "review") view.detail = p.entry_summary?.text || view.detail;
  else if (key === "rejected" && base.key === "rejected") view.detail = base.detail;
  else if (key === "renewal") view.detail = "仍有 " + w.positions + " 笔持仓 · 动态管理已停止";
  else if (key === "paused" && w.pending) view.detail = "仍有挂单，撤单确认前可能成交";
  else if (key === "pending") view.detail = p.entry_preparation?.opening?.branch==="retest" && p.watch?.next ? p.watch.next : "等待成交或撤单确认";
  if (key === "candidate" && draftDeadline(p) <= Date.now())
    view.detail = "修改稿已过期，请调整期限后重新审阅";
  if (key === "reconcile" && base.key === "reconcile" && base.detail) view.detail = base.detail;
  if (w.freshness === "stale" && w.pending > 0) notes.push("挂单为上次记录，等待核对");
  const held = ["managed", "paused_managed", "fixed_stop", "atCost"].includes(key) && w.positions > 0;
  if (held) {
    if (p.state === "paused_entries") notes.push("入场已暂停");
    if (w.remaining == null) notes.push("余量待核对");
    else if (!view.detail.includes("手"))
      view.volume = (w.freshness === "stale" ? "上次持仓 " : "持仓 ") + Number(w.remaining) + " 手";
  }
  const scaleControls = Object.values(w.add_rules ?? {});
  if (w.add_control) notes.push(w.add_control === "stop_add" ? "加仓已停止" : "加仓已暂停");
  else
    for (const code of ["pause_add", "stop_add"]) {
      const count = scaleControls.filter((value) => value === code).length;
      if (count) notes.push(count + " 条加仓规则" + (code === "pause_add" ? "已暂停" : "已停止"));
    }
  if (q) {
    const repair: Record<string, string> = {
      queued: "补查排队中",
      updated: "补查收到数据，等待核验",
      unavailable: "补查来源暂不可用",
      skipped: "补查已取消",
      claimed: "正在补查",
      busy: "等待补查",
      terminal_only: "等待原终端补齐",
      outside_window: "超出补查范围",
      limited: "补查已达上限",
      unconfirmed: "补查未确认",
    };
    notes.push(
      ...[
        q.message,
        q.bar_start && "涉及 " + qualityTime(q.bar_start, true),
        q.checked_at && "上次核验 " + qualityTime(q.checked_at, true),
        q.next_check && "再检查 " + qualityTime(q.next_check, true),
        q.repair && repair[q.repair],
      ].filter((x): x is string => !!x),
    );
  }
  if (held && group === "watch") view.market = marketNote(w, account);
  const reason = view.market ? undefined : reasons[w.reason_code];
  if ((group === "watch" || key === "managed") && reason && reason !== view.detail) notes.push(reason);
  if (notes.length) view.note = notes.join(" · ");
  return view;
}

function legacyPresentation(p: Plan): Presentation {
  const { supervision: s, watch: w, broker_review: review, state, spec } = p;
  const status = s?.status;
  const reason = reasons[s?.reason || w?.waiting_for || ""];
  const next = s?.next_action || w?.next;
  const entry = spec.steps.find((step) => step.intent.action === "open");
  const reference = entry?.intent.price ?? (!p.approved_version ? w?.entry : undefined);
  const unknown = p.commands.find((c) => c.state === "unknown");
  const pending =
    status === "pending" ||
    p.commands.some(
      (c) =>
        ["dispatched", "executing"].includes(c.state) ||
        (c.state === "accepted" && !(p.entry_preparation && status === "waiting")),
    );
  const failedEntry = p.commands.find((c) => c.payload.action === "open" && c.state === "rejected");
  if (unknown || status === "unknown" || w?.waiting_for === "RESULT_UNKNOWN" || s?.reason === "RESULT_UNKNOWN")
    return present("unknown", (unknown ? actions[unknown.payload.action] : "指令") + "结果未知，请核对 MT4");
  if (state === "archived") return present("ended", "已归档");
  if (state === "released" || state === "transferred") return present(state);
  if (!pending && state === "stopped" && canArchiveExpiredPlan(p)) return present("ended", "无关联持仓或挂单 · 可归档");
  if (s?.reason === "BROKER_ACTION_BLOCKED") return present("reconcile", "券商操作受阻 · 核对关联持仓或到期待撤挂单");
  if (Object.keys(review?.quantity_difference || {}).length || Object.keys(review?.protection_conflicts || {}).length)
    return present("positionConflict");
  if (w?.status === "needs_review" || (review?.unresolved_commands?.length && !pending))
    return present("reconcile", reasons[w?.reason || ""]);
  const split = p.split_entries;
  if (split?.some((leg) => leg.state === "needs_review"))
    return present("reconcile", "拆票待核对 · 查看各张票的券商状态");
  if (
    ["active", "paused_entries"].includes(state) &&
    split?.[0].state === "filled" &&
    ["rejected", "expired", "skipped", "cancelled"].includes(split[1]?.state)
  )
    return present("reconcile", "仅首张票成交 · 已成交仓位按批准规则管理，查看余量未入场原因");
  if (
    failedEntry &&
    !review?.orders.length &&
    !p.managed_positions?.length &&
    (state === "stopped" || state === "active")
  ) {
    const code = String(failedEntry.result?.code || "");
    const reason =
      code === "DEVIATION_LIMIT"
        ? "行情偏离超过批准范围"
        : code === "SPREAD_LIMIT"
          ? "点差超过上限"
          : code === "RISK_LIMIT"
            ? "风险超过单笔上限"
            : code === "ACCOUNT_RISK_LIMIT"
              ? "风险超过账户上限"
              : code === "PENDING_DISTANCE"
                ? "挂单价格距现价过近"
                : "";
    return present("rejected", reason || code || "请核对执行记录");
  }
  if (status === "blocked" || status === "interrupted" || state === "blocked" || w?.status === "blocked")
    return {
      ...present(
        "reconcile",
        (status === "interrupted" ? "值守中断" : "执行受阻") + " · " + (reason || next || "检查值守状态"),
      ),
      tone: "blocked",
    };
  if (pending) return present("receipt", s?.next_action || "等待券商确认");
  const receipt = singleEntryReceipt(p);
  if (receipt && p.version === p.approved_version && ["approved", "active", "expired"].includes(state)) {
    const current = review?.orders[0];
    if (
      review &&
      (!review.complete ||
        review.orders.length !== 1 ||
        current?.status !== "position" ||
        current.ticket !== receipt.ticket ||
        current.symbol !== receipt.intent.symbol ||
        current.order_type !== receipt.intent.order_type ||
        !(Number(current.sl) > 0) ||
        !Number.isFinite(Number(current.sl)))
    ) {
      if (
        review.complete &&
        !current &&
        review.history.some((o) => o.ticket === receipt.ticket && o.status === "closed")
      )
        return present("closed", "券商已记录平仓");
      return present("positionConflict", "入场已成交 · 请核对当前持仓和止损");
    }
    return {
      ...present(state === "expired" ? "renewal" : "unmanaged", review ? "仅券商止损" : "已成交 · 查看持仓与保护"),
      single: !!review,
    };
  }
  if (state === "expired" && review?.complete && review.orders.some((o) => o.status === "position"))
    return present("renewal");
  if (state === "completed" || state === "expired") {
    if (w?.reason === "entry_cancelled") return present("withdrawn");
    if (w?.reason === "entry_expired")
      return w.ticket && !w.filled ? { ...present("withdrawn"), note: "到期撤单" } : present("ended");
    return present(state === "completed" ? "closed" : "ended", spec.title);
  }
  if (state === "draft" || (p.approved_version != null && p.approved_version !== p.version))
    return {
      ...present(
        p.approved_version ? "candidate" : "review",
        p.entry_summary?.text ?? (reference ? "参考入场 " + reference : "审阅计划规则"),
      ),
      risk: spec.max_account_risk_usd,
    };
  if (state === "approved") return present("start");
  if (state === "stopped") return { ...present("stopped", next || spec.title), at: w?.next_at };
  if (["paused_entries", "paused"].includes(state) || status === "paused")
    return { ...present("paused", next || spec.title), at: w?.next_at };
  if (!["active", "expiring"].includes(state) || (status && !["watching", "waiting", "inactive"].includes(status)))
    return { ...present("reconcile", "状态待确认 · " + (next || spec.title)), tone: "blocked" };
  if (w?.status === "pending_entry") return { ...present("pending", w.next || "等待挂单成交"), at: w.expires_at };
  const key =
    w?.filled || w?.status === "managing"
      ? "managed"
      : ["pending", "canceling", "updating"].includes(w?.status ?? "")
        ? "pending"
        : w?.status === "entry_sent"
          ? "receipt"
          : "observing";
  return {
    ...present(key, [reason, next].filter(Boolean).join(" · ") || spec.title),
    at: next && next === w?.next ? w?.next_at : undefined,
  };
}
