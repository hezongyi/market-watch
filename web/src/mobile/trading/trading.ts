import {TradingSnapshotStore} from "./tradingSnapshots";
import { pendingSide } from "./opening";
import { lastProfile, dropSnapshot, lastSnapshots, profileActive, readSnapshot, writeSnapshot, type Profile } from "../cache";
import { api } from "../../api";
import { logEvent } from "../logs";

const readFailureState = new Map<string, { loggedAt: number; active: boolean }>();

export function logTradingReadFailure(scope: string, error: unknown) {
  const now = Date.now();
  const previous = readFailureState.get(scope);
  if (previous && now - previous.loggedAt < 60_000) return;
  readFailureState.set(scope, {loggedAt: now, active: true});
  const message = error instanceof Error ? error.message : String(error);
  logEvent({module:"交易", action:"后台数据读取", object:scope, message, level:"warning", result:"failure"});
}

export function clearTradingReadFailure(scope: string) {
  const previous = readFailureState.get(scope);
  if (previous?.active) {
    readFailureState.set(scope, {...previous, active: false});
    logEvent({module:"交易", action:"后台数据读取", object:scope, message:"读取已恢复", result:"recovery"});
  }
}

export type Order = { replay_open_ms?:number; position?: import("./PositionOrigin").PositionInfo; ticket: string; symbol: string; order_type: string; lots: string;
  valuation?: { bid: string; ask: string; tick_size: string; tick_value?:string; observed_at: number } | null;
  open_time?:string; close_price?: string | null; open_price: string; broker_time?: string; commission?: string; swap?: string; profit?: string; sl: string; tp: string; status: string; expected_order_hash: string };
export type Intent = { action: "open" | "modify" | "cancel" | "close"; symbol: string;
  rule_version: string; order_type?: string; lots?: string; price?: string; sl?: string;
  tp?: string; sizing?: string; entry_policy?: string; protection_policy?: string; sl_policy?: string; position_step?: string; original_fraction?: string; close_remaining?: boolean; small_share_policy?: string; ticket?: string; expected_order_hash?: string; max_spread: string;
  max_deviation: string; max_loss_usd: string };
export type CaptureSource = { composite_id: string; revision_id: string; calendar: string };
export type ExitLinePoint = { start: number; field: "open" | "high" | "low" | "close" | "price"; price: string };
export type CandleStop={kind:"candle";timeframe:string;shift:number;atr_period:number;atr_multiple:string;minimum_distance?:string};
export type StopPolicy = {atr_period?:number;mode:"lock"|"cost"|"distance"|"candle"; start:"immediate"|"above"|"below"|"r";
  lock_r?:string; distance?:string; once_at?:number; offset?:number; atr?:string};
export type Boundary = {basis:"trend"|"price"|"sma9_v1";direction:"above"|"below";confirmation:"touch"|"cross"|"close"|"retest";
  retest_bars?:number;price?:string;stop?:"entry"|"fixed"|"lock";target?:string};
export type ManagedExitTrigger = { drawdown_r?:string; boundary?:Boundary; protection?:StopPolicy; candle?: CaptureSource & { timeframe: "M1" | "H1" | "H4" | "D1" }; execute_at?: number;
  after_bars?: number; below_r?: string; points?: ExitLinePoint[]; window_minutes?: number };
type PendingRisk = {price:string;sl:string;lots:string;risk:string;fee?:string;at:number;factor?:string;available?:string;account_risk?:string};
type Watch = { broker?:PendingRisk|null; target?:PendingRisk; reprice_id?:string; candidate_sl?:string; candidate_at?:number; next?: string; next_at?: number; current_sl?: string; status?: string; entry?: string; initial_sl?: string; lots?: string; reference_start?: number;
  trigger_bar_start?: number; ticket?: string; filled?: boolean; reason?: string; waiting_for?: string;
  protection_sl?: string; protection_status?: string; order_type?: string; expires_at?: number;
  cancelling?: boolean; cancel_command_id?: string };
export type CaptureOffset = {enabled:false} | {enabled:true; period:number; multiplier:string};
export function captureText(buy:boolean,opt?:CaptureOffset) {
  const base=buy?"前高":"前低";
  return opt?.enabled===false?base+"（无偏移）":
    base+(buy?" + ":" − ")+(opt?.multiplier??"0.3")+" × ATR"+(opt?.period??14);
}
type StopSample = {sl:string;start:number;end:number;high:string;low:string;open?:string;close?:string;atr?:string};
export type Step = {cancel_entry_remainder?:true;initial_stop_v1?:CandleStop;stop_source?:CaptureSource;capture_fixed_sl?:string;capture_fixed?:boolean; exit_window_seconds?:number; exit_offset?:{base:string;multiplier:string;timeframe:"H4"|"D1";reference?:{atr:string;start:number;history_revision:string}}; portions?:number; defensive?:true; priority?:number; targets?:string[]; trigger?:string; exit_scope?:"selected_positions";
  target_lots?:Record<string,string>; retain_broker_tp?:boolean;
  requires_break_even?:boolean; rule_id?: string; module?: "entry" | "protection" | "add" | "exit"; id: string; after?: string;
  condition?: { market?:CaptureSource; scale?:import("./ScalePolicyEditor").Policy; exit_shape?:{seconds:number;scope?:"selected_positions";offset?:{multiplier:string;timeframe:"H4"|"D1"};timeframe?:"H4"|"D1";drawdown_r?:string;after_bars?:number;below_r?:string}; protection_shape?:{protection?:StopPolicy;boundary?:Boundary;timeframe?:"M1"|"H1"|"H4"|"D1"}; entry_shape?: {trend_pending_v1?:TrendPending;entry_offset_v1?:CaptureOffset;offset_atr_period?:number; basis?:"price"|"trend"|"sma20_v1"; direction?:string; trigger?:string;
    protect_fill?:boolean; timeframe:string; multiplier?:string; max_chase_atr:string; window_minutes?:number}; signal?: CaptureSource & { trend_pending_v1?:TrendPending; offset_atr_period?:number; quality?:{policy:string;reason?:string}; timeframe: string; direction: string; basis?: string; points?:ExitLinePoint[]; base?: string; multiplier?: string;
    max_chase_atr: string; window_minutes: number; reference?: {atr:string;start:number;evidence?:{end:number;algorithm:string;period:number;input_revision:number;run_id:string}} }; capture?: CaptureSource & { entry_offset_v1?:CaptureOffset;trigger?:string; protect_fill?:boolean; timeframe: string; max_chase_atr: string }; kind: string; source?: string; threshold?: string;
    managed_exit?:ManagedExitTrigger; drawing?: {alert_id: string; version: number; mode: string};
    dynamic?: {stop_buffer?: string; composite_id: string; revision_id: string; calendar: string; boundary: string; direction: string; root_policy: string } }; intent: Intent };
export type Recipe = {template_id:string; version:number; name:string; body:{management_end?:"until_flat";slots:string[]; steps:(Step & {dependency?:string;priority?:number})[]}};
export type ManagementRules = { symbol:string; side:"buy"|"sell"; hours:number; rules:import("./PositionRules").Rule[] };
export type EntryForm = {initial_stop_v1?:CandleStop; capture_fixed?:boolean;
  symbol:string; side:"buy"|"sell"; mode:import("./entryPreview").EntryMode; timeframe:string;
  window_minutes?:number; trend_pending_v1?:TrendPending; pendingKind:string; compare:string; onClose:boolean; offset:boolean; protectFill:boolean; captureOffset?:boolean;capturePeriod?:string;captureMultiple?:string; budget:boolean;
  showTp:boolean; target:string; sl:string; tp:string; lots:string; loss:string; spread:string;
  deviation:string; chase:string; multiplier:string; atrPeriod:string; hours:string; days:string;
  entry?:number; management?:number; source_revision?:string; points:ExitLinePoint[];
  rules:import("./PositionRules").Rule[]; scale?:import("./ScaleInRules").ScaleIn; recipe?:Recipe;
};
export type EntryPolicy={mode:"touch_v1"|"manual_v1";parts:number};
export type EntryProgress={awaiting_snapshot?:boolean;parts:number;planned:string;filled:string;pending:string;unsent:string;triggered:boolean;
  active?:string;rejected?:string;position?:string;cancelled?:string;unknown?:string;verified_at?:number;
  orders:{index:number;lots:string;price?:string;ticket?:string;status:string;sl?:string;tp?:string;reason?:string}[]};
export type Spec = { entry_policy?:EntryPolicy; opening_policy_v3?:import("./opening").OpeningPolicy; opening_policy_v2?:import("./opening").OpeningPolicy; entry_draft_v1?:EntryForm; pending_scale?:Step; management_rules?:ManagementRules; idea?:string; group_external?:boolean; split_entry?:"broker_tp_v1";
  template_source?: {template_id:string;version:number;instances?:string[][]};
  positions?:Record<string,string>; max_adds?:number; group_budget_usd?:string; add_deadline?:number;
  external?:Record<string,{ticket:string;symbol:string;expected_order_hash:string;lots_basis:"adoption";risk_basis:string;original_sl?:string}>;
  takeover?:Record<string,{plan_id:string;version:number;generation:number}>;
  schema_version?: number; attached?: {ticket:string; symbol:string}; title: string; entry_deadline?: number | null; expires_at: number|null; management_end?:"fixed"|"until_flat"; max_account_risk_usd: string; notify_ntfy?: boolean; steps: Step[] };
export type Command = { updated_at?:number; entry_progress?:EntryProgress; id: string; version?: number; step_id: string; state: string; result?: Record<string, unknown> | null; payload: Intent };
export type ExitProgress = {ticket:string;state?:string;lots:string;close_lots?:string;confirmed?:boolean;command_id?:string};
export type PortionReview = {step_id:string;command_id:string;plan_id:string;version:number;ticket:string;lots:string;price:string;deadline:number;
  max_spread:string;max_deviation:string;digest:string;number:number;reason:string;trigger:{observed_at:number}};
export type RuleFact = {exit_window_seconds?:number;exit_offset?:Step["exit_offset"];exit_signal?:{execution_deadline?:number};
  drawdown?:{peak_r?:string;exit_r?:string};defensive?:boolean;portion?:{number:number;count:number;verified_at:number;progress?:Record<"confirmed"|"pending"|"failed"|"unsent",string>};boundary?:{armed?:number;expired?:boolean};
  price_places?:number; close_lots?:string; quantity_issue?:string; step_id:string;ticket?:string;position_id:string;module:string;state:string;label:string;entry:string;initial_sl?:string;
  trigger_kind?:string; exit_condition?:ManagedExitTrigger; current_tp?:string;
  targets?:ExitProgress[]; trail?:{state:string;bar_end?:number;stop?:string;previous_sl?:string;reason?:string};
  side:string;comparison:string;level:string;quote?:string;observed_at?:number;progress_r?:string;reason?:string;command_id?:string};
export type ManualImpact = {impact_digest?:string;manual_impacts?:{step_id:string;ticket:string;manager_title:string;version:number;skipped:{module:string}[]}[]};
type EntrySummary = {text:string; basis:string; side:string; symbol:string; timeframe?:string|null; trigger:string; deadline?:number|null};
type AllocationAmounts = { baseline:string; confirmed:string; pending:string; remaining:string; other_closed:string; verified:boolean };
export type WatchOrder = Omit<Order,"expected_order_hash">;
export type Workflow = { created_at?:number|null; interruption?:string|null;in_flight_lots?:string;watch_orders?:WatchOrder[];watch_verified_at?:number;watch_reliable?:boolean; minute_backlog?:{used:number;limit:number;checked_at:number}; touch_progress?:EntryProgress; touch_update?:{latest_due_at?:number;failure_reason?:string|null;target?:{price?:string};evaluated_at?:number;next_due_at?:number;overdue_since?:number;last_confirmed_at?:number}; reconnecting?:boolean;
  withdrawal_reason?:string|null; transfer_targets?:string[]; outcome_code?:string|null; position_conflict?:boolean; managing?:boolean; active_version?:number|null;freshness?:"fresh"|"stale";
  quality?:{reason:string;message:string;requires_review:boolean;checked_at?:number|null;next_check?:number|null;bar_start?:number|null;repair?:string|null};
  actions?:{action:string;available:boolean;reason:string;resolution:string;target:string}[];
  control_seq:number;controls_enabled:boolean;entry_cancelled:boolean;add_control?:string;add_rules?:Record<string,string>;phase:string; group:"processing"|"watching"|"ended"; primary_action:string; running:boolean;
  watch_gap?:{id:string;since:number;reason:string;recovered_at?:number}|null;
  as_of:number; last_checked_at?:number|null; ended_at:number|null; reason_code:string; positions:number; remaining:string|null;
  protected:number|null; pending:number; in_flight:string[]; candidate_version:number|null;
  next:{rule_id?:string;step_id?:string;lots?:string;fraction?:string;deadline?:number;module?:string;trigger_price?:string|null;reference?:string;sl_policy?:string;reason?:string;condition:NonNullable<Step["condition"]>;action:string;
    count:number;remaining?:string;close_remaining:boolean}[];
};
export type Plan = { watch_protection?:boolean; watch_scope?:{version:number;spec:Spec}; entry_progress?:EntryProgress;
  workflow?:Workflow;
  allocation?:AllocationAmounts & { historical?:boolean;count:number; completed:number; reserved:number; conditions:number;
    members:(AllocationAmounts & {ticket:string;position_id:string;sl?:string|null;schedule:string[]})[] };
  entry_summary?:EntrySummary|null;
  approved_entry_summary?:EntrySummary|null;
  account_id?: string;
  entry_preparation?: { opening?:{expected?:number; deadline?:number; start?:number; window?:number; candidate?:[number,string,string]; ordinary?:boolean; branch?:string; terminal?:string}; mode: "pending" | "capture" | "split" | "signal"; started_at: number | null };
  split_entries?: {step_id:string; lots:string; sl:string; tp?:string; state:string; ticket?:string; reason?:string}[];
  managed_positions?:{position_id:string;ticket:string;source_plan_id:string|null;original_lots:string;
    original_fill_guard?:{timeframe:string;version:number;status:string};
    initial_sl?:string|null;risk_basis:string;
    tickets?:{ticket:string;previous_ticket?:string|null;command_id?:string|null;opened?:string|null}[];
    assignments?:{plan_id:string;version:number;generation:number;started_at:number;ended_at:number|null}[];
    manager_plan_id?:string|null;manager_version?:number|null;manager_generation?:number|null;manager_started_at?:number|null}[];
  rules?:RuleFact[]; timeline?: TradingEvent[]; watch?: Watch; id: string; version: number; approved_version: number | null; state: string;
  supervision?: { status: string; reason: string | null; last_checked_at: number | null; last_evaluated_at: number | null; input_at: number | null; command_id: string | null; next_action: string | null };
  broker_review?: { observed_at: number | null; orders: Order[]; history: Order[]; complete: boolean;
    history_truncated: boolean; quantity_difference: Record<string, string>; protection_conflicts: Record<string, unknown>;
    unmatched_tickets?: string[]; unresolved_commands: string[]; next_steps: string[] };
  spec: Spec; conditions?: { step_id: string; version: number; evidence: {
    next_check?:number; input_waiting?:string; input_reason?:string; evaluated_close?:number; evaluated_at?:number;
    evaluated_level?:string; evaluated_price?:string; skipped_close?:number; skipped_reason?:string;
    frozen_stop?:StopSample;
    frozen_trigger?:{stop_evidence?:StopSample;threshold?:string;observed_at?:number;execution_deadline?:number};
    status?:string; stopped?:boolean; daily?:{target?:import("./scaleDisplay").ScaleTarget};once?:{target?:import("./scaleDisplay").ScaleTarget};repeat?:{target?:import("./scaleDisplay").ScaleTarget};
    last_result?:{reason:string;at:number;target?:import("./scaleDisplay").ScaleTarget};
    reference?:string; count?:number; used_lots?:string; reservation?:{lots:string;risk?:string;count:number}; partial?:{remaining:string}; command?:string; request?:{lots:string;risk:string};
    pending?:{ticket:string;price:string}; last_fill?:{ticket:string;price:string;lots:string};
    ticket?:string; protection_status?:string; protection_sl?:string; breakout_atr?:string;
    breakout_bar?:{low?:string|number;high?:string|number;start?:number;end?:number;source_confirmed?:boolean};
    protection_revision?:string|number; targets?:ExitProgress[];exit_triggered?:boolean; position_id?:string; transferred_to?:string; reason?: string; unavailable_at?: number; observed_at?: number; threshold?: string; source?: string } }[]; past_approvals?:{version:number;spec:Spec;approved_at:number}[]; approved_spec: Spec | null; digest: string; commands: Command[] };
export type EquityRisk = { calendar_year?: number; fixed_year?: number | null; years?: number[]; difference?: string | null; paused_at: number | null; hour_complete?: boolean; basis_reason?: string | null; year: number | null; started_at: number | null; peak_at: number | null;
  peak: string | null; adjusted_peak: string | null; paused: boolean; real_equity: string | null;
  percent: string | null; band: "unknown" | "normal" | "watch" | "warning" | "limit"; reason: string | null };
export type EquityDay = { day: number; as_of: number; realized_pl?: string; source: "estimated" | "observed" | "workbook";
  equity: string | null; real_equity: string | null; reason: string | null };
export type EquityPeriod = "30" | "3m" | "6m" | "year";
export type EquityHistory = { series?:string; annual?: { peak: string; peak_at: number } | null; start: number; end: number; years: number[]; items: EquityDay[] };
type DirectEntry = { remaining_slots?:number; fees?:Record<string,{minimum:string;per_lot:string}>; enabled: boolean; risk_usd: string; account_risk_usd: string; current_risk_usd?: string | null;
  daily_limit: number; used: number; remaining: number; reset_at?: number };
export type TrendPending = {missed:"wait"|"end"|"chase"; max_chase_r?:string; window_minutes?:number;
  invalidation?:{price:string;direction:"above"|"below";confirmation:"touch"|"close";timeframe?:"H1"|"H4"|"D1"}};
export type Account = {validation_guard?:string;sequence?:number;watch_v1?:boolean;watch_health?:{market?:{
  calendar:"current"|"limited"|"unavailable"|"unsupported";retry_at?:number|null;
  states:Record<string,{phase:string;until?:number|null}>
};checked_at?:number;worker?:number|null;notifications:string};touch_entry_v1?:boolean;until_flat_available?:boolean; trend_pending?:{gtc?:{required:number;admitted:boolean;missing:string[];reason?:string|null};format:number;required:number;current:boolean;admitted?:boolean;missing:Record<string,string[]>;
  captured_at?:number;ea_build?:string;agent_build?:string;gateway?:number;blockers?:string[];
  symbols?:Record<string,{gtc?:{kinds:string[];can_submit:boolean;rolling:boolean;reason?:string|null;rolling_reason?:string|null};trade_allowed:boolean;tape:boolean;bounded_market:boolean;can_chase?:boolean;chase_reason?:string;reason?:string;frames?:string[];kinds?:string[];stops?:string[];can_protect?:boolean;can_cancel?:boolean;can_reconcile?:boolean;can_submit?:boolean}>};candle_stop_v1?:boolean; opening_editor_v2?:boolean; entry_editor_v1?:boolean; unknown_commands?:{id:string;plan_id:string;symbol?:string}[]; stop_indicators?:Record<string,string[]>; entry_indicators?:Record<string,string[]>; capture_sources?: Record<string, CaptureSource>; exit_sources?: Record<string, CaptureSource>; generation?: number; equity_risk?: EquityRisk; id: string; display_login?: string; enabled?: boolean; archive_first_year?: number | null; archive_account_ids?: string[]; identity: { broker: string; server: string; login: string; environment: string; currency: string };
  direct_entry?: DirectEntry;
  page?: { group_cursors?:Record<string,string|null>;cursor?:string|null;snapshot?:string;counts?:Record<Workflow["group"],number>;positions_total?:number;pending_total?:number;watching_total?:number;orders_total: number; history_total: number; plans_total: number; next_order_offset: number | null; next_history_offset: number | null; next_plan_offset: number | null };
  observed_at: number | null; blockers: string[]; plans: Plan[];
  snapshot: { complete?: boolean; equity?: string; balance?: string; free_margin?: string; captured_at?: number;
    ea_online?: boolean; broker_online?: boolean; trading_allowed?: boolean; history_truncated?: boolean; protection_conflicts?: Record<string, unknown>;
    instruments?: { symbol: string; version: string; lot_min: string; lot_step: string; tick_size?: string; tick_value?: string;
      lot_max?: string; stop_distance?: string; freeze_distance?: string; margin_per_lot?: string; trade_allowed?: boolean; usd_contract_size?: string | null }[];
    quotes?: Record<string, { bid: string; ask: string; observed_at: number }>;
    usd_chf_quote?: { bid: string; ask: string; observed_at: number } | null;
    orders: Order[]; history?: Order[] } };
export type TradingEvent = { id: string; kind: string; observed_at: number; occurred_at?: number; plan_id?: string; command_id?: string; payload: Record<string, unknown> };
export type DirectOpenState = {
  snapshot: {references?: Account["snapshot"]["quotes"]} & Pick<Account["snapshot"], "instruments" | "quotes" | "usd_chf_quote" | "free_margin" | "captured_at" | "ea_online" | "broker_online">;
  enabled?: boolean;
  observed_at?: number | null;
  direct_entry: DirectEntry; limits: Record<string, { spread: string; deviation: string }>;
  blockers: string[]; command: Command | null; request_not_accepted?: boolean;
};

export function plansForTicket(plans: Plan[], ticket: string): Plan[] {
  return plans.filter(plan => {
    const tickets = new Set<string>();
    if (plan.spec.attached?.ticket) tickets.add(plan.spec.attached.ticket);
    for(const part of (plan.entry_progress??plan.workflow?.touch_progress)?.orders??[]) if(part.ticket)tickets.add(part.ticket);
    if (plan.watch?.ticket) tickets.add(plan.watch.ticket);
    for (const step of plan.spec.steps) if (step.intent.ticket) tickets.add(step.intent.ticket);
    for (const event of plan.timeline || []) if (typeof event.payload.ticket === "string") tickets.add(event.payload.ticket);
    for (const command of plan.commands) {
      if (command.payload.ticket) tickets.add(command.payload.ticket);
      for (const key of ["order", "remaining_order"]) {
        const value = command.result?.[key];
        if (value && typeof value === "object" && "ticket" in value && typeof value.ticket === "string") tickets.add(value.ticket);
      }
    }
    for (const order of plan.broker_review?.orders || []) tickets.add(order.ticket);
    for (const order of plan.broker_review?.history || []) tickets.add(order.ticket);
    return tickets.has(ticket);
  });
}

export function accountMode(account: Account) {
  if (account.identity.environment === "archived") return "已归档";
  return account.identity.environment === "live" ? "实盘" : "模拟";
}

export const blockerLabels: Record<string, string> = { RESULT_UNKNOWN: "存在未知结果，请用 MT4 核对", ACCOUNT_DISABLED: "账户尚未启用", BRIDGE_OFFLINE: "桥接离线", SNAPSHOT_STALE: "账户状态已过期", EA_ONLINE: "EA 离线", BROKER_ONLINE: "券商离线", TRADING_ALLOWED: "终端交易许可关闭", COMPLETE: "账户遍历不完整", SNAPSHOT_ERRORS: "终端读取异常", DEMO_ONLY: "仅允许模拟账户" };
export const eventLabels: Record<string, string> = {
  workflow_issue:"值守异常提醒", workflow_recovered:"值守提醒已解除",
  guard_revalidated:"已按最新止损复核保护", protection_missed:"一次保护已过期", protection_waiting:"等待保护执行条件恢复", rolling_reprice:"申请更新挂单价格",rolling_cancel:"申请撤销原票",trend_chase_dispatch:"派发有限追入",market_close_checked:"已检查收盘条件",
  protection_frozen:"已锁定保护依据", protection_armed:"保护已启动", trail_armed:"移动保护已启动",
  trail_preserved:"保留原止损", trail_triggered:"已提交保护止损", initial_stop_superseded:"原指令未派发，已登记新止损与手数",initial_stop_repriced:"派发前更新止损与手数",initial_stop_replaced:"已按新止损重新提交挂单",opening_preflight:"开市前检查",opening_recovered:"异常点差已复核",opening_observed:"开市行情核验",opening_dispatch:"开市指令派发",opening_cancel_fill:"撤单时已成交",opening_retest_invalid:"回踩挂单失效，等待撤单核对",opening_repriced:"开市价格更新",scale_updated:"加仓状态更新", scale_fill_extended:"加仓成交量已核实", position_closed_by_broker:"券商已确认全部平仓", group_exit_started:"整组退出已开始", rule_skipped:"已跳过冲突动作", management_released:"已解除托管", position_received:"已接管持仓", position_transferred:"持仓已转交", handoff_completed:"交接完成", plan_applied: "已批准并应用修改", plan_completed: "计划已完成", capture_protected: "保护止损已确认", capture_protection_noop: "保留原止损", equity_reference_changed: "年度回撤基准已更新", equity_entries_paused: "年度回撤触线，已暂停开仓", equity_entries_resumed: "已手动恢复开仓", plan_reactivated: "计划重新激活", execution_enabled: "账户交易已开启", execution_disabled: "账户交易已关闭", entry_skipped: "手数不足，已跳过入场", broker_exit_observed: "已见平仓记录，余量待核对", protection_changed: "券商保护异常，已暂停新增风险", broker_entry_filled: "挂单已成交", broker_ticket_closed: "券商历史已平仓", broker_partial_exit: "券商历史分批平仓", broker_order_cancelled: "券商历史挂单已撤销", command_accepted: "指令已受理", command_dispatched: "指令已发送", command_unknown: "交易结果未知", command_succeeded: "券商已确认", command_rejected: "交易已拒绝", command_expired: "指令已过期", bridge_receipt: "终端回报", management_blocked: "管理已停止", management_triggered: "管理条件触发", plan_saved: "计划已保存", plan_approved: "计划已批准", plan_control: "计划控制", plan_expired: "计划已到期", plan_archived: "计划已归档", expiry_cancel_skipped: "到期核对：入场已非挂单" };
export const phases: Record<string, string> = { accepted: "已受理", dispatched: "已发送", executing: "终端处理中",
  succeeded: "券商已确认", rejected: "已拒绝", unknown: "回执待核对", expired: "指令已过期" };
export const actions: Record<string, string> = { open: "开仓 / 挂单", modify: "修改订单", cancel: "撤销挂单", close: "平仓" };
export const orderTypes = [ { value: "buy", label: "市价买入" }, { value: "sell", label: "市价卖出" },
  ...Object.entries(pendingSide).map(([value,label])=>({value,label})) ];
export type EquityReading = { value: string; band?: EquityRisk["band"]; year?: number };

export function equityReadingKeys(account: Account) {
  const prefix = JSON.stringify(["equity-card", account.id, account.identity.currency]);
  return { real: prefix, drawdown: prefix + "/drawdown" };
}

export type Activation={expires:number;token:string;enabled:boolean};
type StartRequest={account_id:string;plan_id:string;version:number;digest:string;expires:number;token:string;idempotency_key:string};
export const accountPreference = "trading-account-selection";
export const ARCHIVE_ALL_ID = "archive-all";
export class TradingSession {
  chartIntent?:import("./chartDraft").ChartIntent;
  private cacheAllowed = true;
  preferred = "";

  static async lastSession(origin: string) {
    const cached = await lastSnapshots<Account[]>(origin, "trading-accounts", accountPreference);
    if (!cached) return;
    const session = new TradingSession(cached.profile);
    session.acceptCache(cached.saved, cached.selected?.value);
    return {session, timezone:cached.timezone, theme:cached.theme};
  }

  private acceptCache(saved?: {value:Account[];readAt:number}, preferred?:string) {
    if (!this.cacheAllowed || !this.profile || !profileActive(this.profile) || this.accounts.length ||
        !Array.isArray(saved?.value) || !saved.value.length) return false;
    this.preferred = preferred ?? "";
    const items = saved.value;
    const aggregate = preferred === ARCHIVE_ALL_ID && items.some(item=>item.identity.environment==="archived");
    this.selected = aggregate ? ARCHIVE_ALL_ID : (items.find(item=>item.id===preferred) ??
      items.find(item=>item.identity.environment==="demo") ?? items[0]).id;
    this.accounts = items;
    this.readAt = saved.readAt;
    return true;
  }

  denyAccounts() {
    this.snapshots.clear();
    this.cacheAllowed = false;
    this.accounts = [];
    this.preferred = "";
    this.selected = "";
    this.readAt = undefined;
    if(this.profile && profileActive(this.profile)) void dropSnapshot(this.profile,"trading-accounts").catch(()=>{});
  }

  private readonly starting=new Map<string,StartRequest>();

  async approveAndStart(account_id:string,p:Plan,approval:Activation){
    const trading=this.client;
    const name="oms-start/"+JSON.stringify([account_id,p.id,p.version,p.digest]);
    const prior=this.starting.get(name) ?? (this.profile
      ? (await readSnapshot<StartRequest>(this.profile,name))?.value : undefined);
    const request=prior??{account_id,plan_id:p.id,version:p.version,digest:p.digest,
      expires:approval.expires,token:approval.token,idempotency_key:crypto.randomUUID()};
    const clear=async()=>{
      this.starting.delete(name);
      if(this.profile)await dropSnapshot(this.profile,name).catch(()=>{});
    };
    if(prior){
      const receipt=await trading.planAction<{found:boolean}>("lookup",prior);
      if(receipt.found){
        const latest=await trading.plan(account_id,p.id);
        await clear();
        return latest;
      }
    }
    this.starting.set(name,request);
    if(this.profile)await writeSnapshot(this.profile,name,request);
    try{
      const plan=await trading.planAction<Plan>("activate",request);
      await clear();
      return prior ? trading.plan(account_id,p.id) : plan;
    }catch(error){
      const status=(error as {status?:number}).status;
      if(status===409||status===422){await clear();throw error;}
      throw new Error("启动结果待核对，请再次点击以核对原请求");
    }
  }
  readonly snapshots: TradingSnapshotStore;
  constructor(readonly profile?: Profile, readonly transport=api, readonly client=trading) {this.snapshots=new TradingSnapshotStore(profile);}
  readonly readings = new Map<string, EquityReading>();
  readonly pendingAmendments = new Map<string, PendingAmendment>();
  readonly planDetails = new Map<string, Plan>();
  readonly planSummaries = new WeakSet<Plan>();

  async recoverAmendment(key: string) {
    if (!this.profile || this.pendingAmendments.has(key)) return this.pendingAmendments.get(key);
    const saved = await readSnapshot<PendingAmendment>(this.profile, "trading-amendment/" + key);
    return saved?.value;
  }

  async rememberAmendment(key: string, attempt?: PendingAmendment) {
    if (attempt) this.pendingAmendments.set(key, attempt);
    else this.pendingAmendments.delete(key);
    if (!this.profile) return;
    try {
      if (attempt) await writeSnapshot(this.profile, "trading-amendment/" + key, attempt);
      else await dropSnapshot(this.profile, "trading-amendment/" + key);
    } catch {
      // The same signed-in app session can still retry from memory.
    }
  }

  rememberEquity(account: Account) {
    const risk = account.equity_risk;
    if (!risk) return;
    const keys = equityReadingKeys(account);
    const save = (key: string, value: string, band?: EquityRisk["band"], year?: number) => {
      const previous = this.readings.get(key);
      if (previous?.value === value && previous.band === band && previous.year === year) return;
      const reading = {value, band, year};
      this.readings.set(key, reading);
      if (this.profile) void writeSnapshot(this.profile, key, reading).catch(() => {});
    };
    if (risk.real_equity != null) save(keys.real, risk.real_equity);
    if (risk.percent != null && risk.year != null) save(keys.drawdown, risk.percent, risk.band, risk.year);
  }

  accounts: Account[] = [];
  selected = "";
  readAt?: number;
  readonly events = new Map<string, { items: TradingEvent[]; next_cursor: string | null }>();

  async restoreAccounts(active:()=>boolean) {
    if (!this.profile || !this.cacheAllowed) return false;
    const [saved, preference] = await Promise.all([
      readSnapshot<Account[]>(this.profile, "trading-accounts"),
      readSnapshot<string>(this.profile, accountPreference),
    ]);
    return active() && this.acceptCache(saved, preference?.value);
  }

  rememberAccounts(accounts: Account[]) {
    this.cacheAllowed = false;
    this.accounts = accounts;
    if (this.profile) void writeSnapshot(this.profile, "trading-accounts", accounts).catch(() => {});
  }
}

export type PendingAmendment = {draft: Plan; review: AmendmentReview; key: string; routeKey?: string};

// Store only the retry key. A changed review or control sequence is a different intent.
type PlanRequest={account_id:string;plan_id?:string;idempotency_key:string;[key:string]:unknown};
async function submitPlan<T=Plan>(path:string, body:PlanRequest):Promise<T>{
  const profile=await lastProfile(window.location.origin);
  if(!profile)throw Error("请先核对登录状态");
  // Relative terms belong to the intent. Client-generated deadline placeholders
  // must survive a restart verbatim for the server to match the original request.
  const terms=path==="/trading/plans" ? body.entry_terms as {hours?:number;days?:number}|undefined : undefined;
  const spec=body.spec as Spec;
  const stable=terms ? {...body,spec:{...spec,
    entry_deadline:terms.hours ? undefined : spec.entry_deadline,
    expires_at:terms.days ? undefined : spec.expires_at}} : body;
  const intent=JSON.stringify([profile.subject,path,{...stable,idempotency_key:undefined}]);
  const hash=await crypto.subtle.digest("SHA-256",new TextEncoder().encode(intent));
  const name="oms-write/"+Array.from(new Uint8Array(hash),v=>v.toString(16).padStart(2,"0")).join("");
  async function recover(planId?:string,commandId?:string):Promise<T>{
    if(path==="/trading/portion-retry" && commandId)return {command_id:commandId} as T;
    if(!planId)throw Error("请刷新计划核对操作结果");
    const latest=await trading.plan(body.account_id,planId);
    if((body.control==="stop_management" || body.control==="pause_entries") && latest.state==="active")
      throw Error("原请求已处理，计划随后恢复值守，请刷新后重新核对");
    return latest as T;
  }
  async function send(){
    if(!profile || !profileActive(profile))throw Error("会话已结束");
    type Retry={key:string;entry_deadline?:number|null;expires_at:number|null};
    const prior=(await readSnapshot<string|Retry>(profile,name))?.value;
    const retry=typeof prior==="object" ? prior : undefined;
    const request={...body,idempotency_key:(typeof prior==="string"?prior:retry?.key) || body.idempotency_key,
      ...(terms && retry ? {spec:{...spec,entry_deadline:retry.entry_deadline,expires_at:retry.expires_at}} : {})};
    const clear=()=>dropSnapshot(profile,name).catch(()=>{});
    if(prior){
      const receipt=await api<{found:boolean;plan_id:string;command_id?:string}>("/trading/requests/lookup",request);
      if(receipt.found){
        const latest=await recover(receipt.plan_id,receipt.command_id);
        await clear();
        return latest;
      }
    }
    await writeSnapshot(profile,name,terms ? retry ?? {key:request.idempotency_key,
      entry_deadline:spec.entry_deadline,expires_at:spec.expires_at} : request.idempotency_key);
    if(!profileActive(profile))throw Error("会话已结束");
    try{
      const result=await api<T>(path,request);
      const ids=result as {id?:string;command_id?:string};
      const latest=prior?await recover(body.plan_id??ids.id,ids.command_id):result;
      await clear();
      return latest;
    }catch(error){
      if([409,422].includes((error as {status:number}).status))await clear();
      throw error;
    }
  }
  return navigator.locks ? navigator.locks.request(name,send) : send();
}

const routes = {
  save: "plans", review: "preview", preview: "preview-entry", approve: "approve",
  manual: "commands", control: "control", lookup: "requests/lookup",
  trend: "trend-preview", entry_stop: "entry-stop",
} as const;
export type PlanOperation = keyof typeof routes | "activate" | "apply";
export type PlanAction = <T=Plan>(name:PlanOperation, body:Record<string,unknown>, signal?:AbortSignal)=>Promise<T>;

const liveAction: PlanAction = <T,>(name:PlanOperation, body:Record<string,unknown>, signal?:AbortSignal) => {
  const path = name === "activate" || name === "apply"
    ? `/trading/plans/${encodeURIComponent(String(body.plan_id))}/${name === "activate" ? "approve-and-start" : "apply"}`
    : "/trading/" + routes[name];
  return ["save","approve","control","apply"].includes(name)
    ? submitPlan<T>(path, body as PlanRequest)
    : api<T>(path, body, signal);
};

export function createTrading(api: typeof import("../../api").api,planWrite:typeof submitPlan, planAction:PlanAction) {
 return {
  planAction,
  history: (accountId: string, period: EquityPeriod, year: number, signal: AbortSignal, accountIds?: string[]) => {
    const query = new URLSearchParams({ account_id: accountIds?.[0] ?? accountId, period, year: String(year), granularity: "day" });
    accountIds?.forEach(id => query.append("account_ids", id));
    return api<EquityHistory>(`/trading/equity/history?${query}`, undefined, signal);
  },
  setEquityYear: (account_id: string, year: number | null, expected_year: number | null, idempotency_key: string) =>
    api<EquityRisk>("/trading/equity/reference", { account_id, year, expected_year, idempotency_key }),
  resumeEquity: (account_id: string, paused_at: number, idempotency_key: string) =>
    api<EquityRisk>("/trading/equity/resume", { account_id, paused_at, idempotency_key }),
  execution: (account: Account, enabled: boolean, key: string) => api<{id: string; enabled: boolean}>("/trading/execution", {
    account_id: account.id, environment: account.identity.environment, enabled, idempotency_key: key,
  }),
  accounts: (signal?: AbortSignal) => api<{ items: Account[] }>("/trading/accounts", undefined, signal),
  summary: (signal: AbortSignal) => api<{items: Account[]}>("/trading/accounts/summary", undefined, signal),
  overview: (id: string, signal: AbortSignal) => api<Account>(`/trading/overview?account_id=${encodeURIComponent(id)}`, undefined, signal),
  plan: (account: string, plan: string, signal?: AbortSignal) => api<Plan>(`/trading/plans/${encodeURIComponent(plan)}?account_id=${encodeURIComponent(account)}`, undefined, signal),
  templates: (account_id:string,cursor:number) => api<{items:Recipe[];next_cursor:number|null}>(`/trading/templates?${new URLSearchParams({account_id,cursor:String(cursor)})}`),
  saveTemplate: (body:unknown) => api<Recipe>("/trading/templates",body),
  save: (body: unknown) => planAction("save", body as PlanRequest),
  directOpenState: (account_id: string, pending: {key: string; observedAt: number} | undefined, signal: AbortSignal) =>
    api<DirectOpenState>(`/trading/direct-open?${new URLSearchParams({ account_id, ...(pending ? {
      request_key: pending.key, quote_observed_at: String(pending.observedAt),
    } : {}) })}`, undefined, signal),
  directOpen: (account_id: string, body: { entry_policy?:EntryPolicy; idempotency_key: string; symbol: string; order_type: "buy" | "sell"; sl: string; tp?: string; risk_usd: string;
    review: {price: string; observed_at: number; rule_version: string; lots: string} }) =>
    api<Command>("/trading/direct-open", { account_id, ...body }, AbortSignal.timeout(10_000)),
  refreshEntry: (account_id: string, plan: Plan, idempotency_key: string) =>
    planWrite(`/trading/plans/${encodeURIComponent(plan.id)}/refresh-entry`, {
      account_id, plan_id: plan.id, version: plan.version, idempotency_key,
    }),
  preview: (account_id: string, plan_id: string) => planAction<ManualImpact & { issues: string[]; steps?: {check?: {target?: Watch}; error?: {message?: string}}[] }>("review", { account_id, plan_id }),
  review: (account_id: string, plan_id: string) => planAction<AmendmentReview>("review", { account_id, plan_id }),
  reviewRelease: (account_id:string, plan_id:string) =>
    api<ReleaseReview>(`/trading/plans/${encodeURIComponent(plan_id)}/release/preview`, {account_id,plan_id}),
  release: (account_id:string, plan:Plan, review_digest:string, idempotency_key:string) =>
    planWrite(`/trading/plans/${encodeURIComponent(plan.id)}/release`, {account_id,plan_id:plan.id,version:plan.version,
      digest:plan.digest,review_digest,idempotency_key}),
  apply: (account_id: string, p: Plan, review_digest: string, key: string,confirm_entry?:boolean) =>
    planAction("apply", { account_id, plan_id: p.id, version: p.version,
      confirm_entry,approved_version: p.approved_version ?? 0, digest: p.digest, review_digest, idempotency_key: key }),
  openingContext:(account_id:string,symbol:string)=>api<import("./opening").OpeningContext>("/trading/opening-context",{account_id,symbol}),
  previewEntry: (account_id: string, plan_id: string) =>
    planAction<{deferred_entry?:boolean;opening_estimates?:import("./opening").OpeningEstimate[];waiting?:string[];activation?:Activation;exit_queue?:AmendmentReview["exit_queue"];plan_id: string; version: number; digest: string; issues: string[]; next_close?: number; split_budget?:SplitBudget; steps?: {allocation?:string[];trend?:{line:string;offset:string;price:string;reference_end:number;history_gaps?:number[][]};fee_usd?:string;limiting_factor?:string;stop_evidence?:{historical?:boolean;end:number};stop?:string;lots?:string; worst_risk?:string; estimated_at?:number; reference_end?:number; estimate_unavailable?:string; estimate_basis?:string; error?: {message: string}}[]}>("preview", {account_id, plan_id}),
  approveEntry: (account_id: string, p: Plan, idempotency_key: string, review?: Activation) =>
    planWrite("/trading/approve-entry", {review_token:review?.token,review_expires:review?.expires,control_seq:p.approved_version?p.workflow?.control_seq:undefined,account_id, plan_id: p.id, version: p.version, digest: p.digest, idempotency_key}),
  reviewPortion:(account_id:string,p:Plan,step_id:string,command_id:string)=>api<PortionReview>("/trading/portion-review",
    {account_id,plan_id:p.id,version:p.version,step_id,command_id}),
  retryPortion:(account_id:string,{plan_id,version,step_id,command_id,deadline,price,digest}:PortionReview,idempotency_key:string)=>
    planWrite<{command_id:string}>("/trading/portion-retry",{account_id,plan_id,version,step_id,command_id,deadline,price,digest,idempotency_key}),
  approve: (account_id: string, p: Plan, key: string,impact_digest?:string) => planAction("approve", { account_id,impact_digest, plan_id: p.id, version: p.version, digest: p.digest, idempotency_key: key }),
  submit: (account_id: string, p: Plan, step_id: string, key: string) => planAction<Command>("manual", { account_id, plan_id: p.id, version: p.approved_version || p.version, step_id, idempotency_key: key }),
  workflowControl:(account_id:string,p:Plan,control:string,idempotency_key:string,rule_id?:string)=>planAction("control",{
    account_id,plan_id:p.id,version:p.version,approved_version:p.approved_version,control_seq:p.workflow?.control_seq,
    control,rule_id,...(control==="review_gap"?{gap_id:p.workflow?.watch_gap?.id}:{}),idempotency_key}),
  control: (account_id: string, p: Plan, control: string, key: string, archive_reason?: "reviewed" | "voided") => planAction("control", {
    account_id, plan_id: p.id, version: control === "archive" ? p.approved_version ?? p.version : p.approved_version,
    control_seq:control==="archive"?undefined:p.workflow?.control_seq,control, archive_reason, idempotency_key: key }),
  state: (account_id: string, offset: string, value: number, signal?: AbortSignal) => api<Account>(`/trading/state?account_id=${encodeURIComponent(account_id)}&${offset}=${value}`, undefined, signal),
  workflowPage:(account_id:string,cursor:string,signal:AbortSignal,group?:string)=>
    api<{plans:Plan[];page:{cursor:string|null;snapshot:string}}>(
      `/trading/plans/summary?account_id=${encodeURIComponent(account_id)}&cursor=${encodeURIComponent(cursor)}&limit=50${group?"&group="+encodeURIComponent(group):""}`,undefined,signal),
  planPage: (account_id: string, offset: number, signal?: AbortSignal) =>
    api<{account_id: string; plans: Plan[]; page: Pick<NonNullable<Account["page"]>, "plans_total" | "next_plan_offset" | "watching_total">}>(
      `/trading/plans?account_id=${encodeURIComponent(account_id)}&plan_offset=${offset}`, undefined, signal),
  events: (account_id: string, signal?: AbortSignal, before?: string) => api<{ items: TradingEvent[]; next_cursor: string | null }>(`/trading/events?account_id=${encodeURIComponent(account_id)}${before ? `&before=${encodeURIComponent(before)}` : ""}`, undefined, signal),
};
}
export const trading = createTrading(api,submitPlan,liveAction);

export type ReleaseReview = {
  version:number; digest:string; review_digest:string;
  items:{position_id:string; ticket:string; symbol:string; lots:string; sl:string; tp:string;
    rules:{step_id:string; module:string; side:string; comparison:string; level:string}[]}[];
};

export type SplitBudget = { status:"estimated" | "awaiting_snapshot"; initial_risk_usd?:string;
  account_risk_usd?:string; margin?:string; currency?:string };

export type AmendmentReview = {
  deferred_levels?:string[]; current_sl?:string;
  exit_queue?:{remaining_portions?:number|null;maximum:number;rules:{step_id:string;targets:number;ahead:number;commands:number;seconds:number;default_seconds:number;suggested_seconds:number;
    source:string;max_spread:string;max_deviation:string}[]};
  group_external?:boolean;
  issues: string[]; digest: string; review_digest: string; version: number; approved_version: number|null;
  holdings?: Record<string,{fill_guard?:{version:number;state:{protection_retry?:string}};ticket:string;lots:string;sl:string;tp:string;entry:string;basis:string;initial_sl:string|null;
    from_plan:string|null;prior:{step_id:string;state:string;module?:string;group_exit?:boolean;targets?:ExitProgress[]}[];issue?:string}>;
  ticket: string; lots: string; entry: string; initial_sl: string; immediate: string[];
  removed?: string[];
  steps: {allocation_change?:{count:number;retired:string[]};scope_change?:{previous_count:number;count:number;previous_lots:string;lots:string;added:string[];reference?:string};
    alias?:string;worst_risk?:string;group_risk?:string;account_risk?:string;available?:string;
    requires_break_even?:boolean;original_fraction?:string;targets?:{alias:string;schedule?:string[];reset?:{previous:number;count:number;closed:string;remaining:string};future?:boolean;ticket?:string;lots?:string; remaining_lots?:string; entry?:string; stop?:string; current_tp?:string;requires_broker_tp_clear?:string}[];
    step_id: string; state: string; module: string; lots?: string; side?: string; comparison?: string; level?: string; stop?: string; change?: string;
    tp?:string;current_tp?:string;remaining_lots?:string;trigger_kind?:string;exit_condition?:ManagedExitTrigger}[];
};

// Keep the exact reviewed payload for retries after a lost approval response.
export async function confirmInitial(accountId:string, plan:Plan, key:string, reviews:Record<string,string>,client=trading) {
  const id=JSON.stringify([accountId,plan.id,plan.version,plan.digest,key]);
  if(!reviews[id]){
    const review=await client.review(accountId,plan.id);
    const entry=plan.spec.steps[0];
    if(review.issues.length || !review.review_digest || review.digest!==plan.digest ||
       entry?.module!=="entry" || review.immediate.length!==1 || review.immediate[0]!==entry.id)
      throw new Error(review.issues.join("、")||"计划已更新，请重新审阅入场");
    reviews[id]=review.review_digest;
  }
  return client.apply(accountId,plan,reviews[id],key,true);
}
