import { ChevronRight, CircleAlert, CircleCheck, Target } from "lucide-react";
import { displayLocalTime, displayOffset, displayTime } from "../displayTime";
import { displayDecimal, price } from "./format";
import { Button } from "../components/ui/button";
import { ruleAction, ruleCondition, ruleQuery, waitingRules } from "./PlanOverview";
import { actions, eventLabels, phases, type Command, type Plan, type RuleFact, type Step, type TradingEvent } from "./trading";

const controls: Record<string, string> = {
  review_gap: "已核对值守中断记录",
  activate: "已启用值守", pause_entries: "入场已暂停", stop_management: "管理已停止",
};

const scaleStates: Record<string, string> = {
  pending: "加仓挂单已确认", canceling: "正在撤销加仓挂单", paused: "已暂停加仓",
  stopped: "已停止新增仓位", skipped: "本次加仓已跳过", needs_review: "加仓待核对",
  waiting_break_even: "等待原仓保本",
};
const scaleReasons: Record<string, string> = {
  PARTIAL_FILL: "加仓部分成交，余量待核对", FILLED: "加仓已成交", REJECTED: "加仓被拒", EXPIRED: "加仓挂单已到期",
  SCALE_GAP: "间距不足，跳过本次加仓", SCALE_LIMIT: "目标超过停止边界",
  GROUP_RISK_LIMIT: "风险额度不足", ENTRY_LEVEL_PASSED: "目标价已触及",
  PENDING_CHANGED: "加仓挂单参数已变动", FILL_REVIEW: "加仓成交待核对",
  COVERAGE_UNKNOWN: "行情覆盖不足，暂停加仓", REDUCTION: "减仓优先，跳过本次加仓",
  FLATTEN: "全平优先，停止加仓", DAY_COVERAGE_UNKNOWN: "今日行情不完整，跳过加仓",
  CHASE_LIMIT: "超出追入范围", WINDOW_MISSED: "加仓窗口已结束", NO_CATCH_UP: "已突破，不再补入",
  DAILY_LIMIT: "今日已加仓", GROUP_RESERVED: "本组已有加仓占用",
};

function scaleLabel(event: TradingEvent) {
  const p = event.payload;
  const reason = String(p.reason ?? "");
  const status = String(p.status ?? "");
  return scaleReasons[reason] || scaleStates[status];
}

function waitingGuardSnapshot(plan: Plan, cmd: Command) {
  return cmd.state === "succeeded" && cmd.payload.action === "modify" &&
    !cmd.result?.snapshot_confirmed_at && plan.timeline?.some(e =>
      e.command_id === cmd.id && e.kind === "trail_triggered" && e.payload.once_at);
}

function eventLabel(event: TradingEvent, plan: Plan) {
  if (event.kind === "workflow_issue" && typeof event.payload.reason==="string" && incidentLabels[event.payload.reason])
    return incidentLabels[event.payload.reason];
  if (event.kind === "scale_updated") return scaleLabel(event) || "加仓状态更新";
  const control = event.kind === "plan_control" && controls[String(event.payload?.control)];
  const command = event.command_id && plan.commands.find(c => c.id === event.command_id);
  const action = command && actions[command.payload.action];
  if (event.kind === "command_succeeded" && command && waitingGuardSnapshot(plan, command))
    return "终端已回执，等待券商快照";
  return (control || eventLabels[event.kind] || event.kind) + (action ? " · " + action : "");
}

const verifiedEvents=new Set(["touch_placed","touch_filled","break_even","take_profit"]);
const incidentLabels:Record<string,string>={
  touch_placed:"首仓挂单已核实", touch_filled:"首仓全部成交", touch_partial:"入场部分成交",
  touch_late_fill:"余单已成交",touch_remainder:"持仓已平，仍有挂单",touch_recovered:"值守已恢复",
  break_even:"保本止损已核实",take_profit:"止盈修改已核实",
  attention:"计划需要处理",gap_review:"中断记录待核对",
  unknown:"交易结果待核对", offline:"值守连接中断", missing_sl:"持仓缺少止损",
  coverage:"实时分钟观测中断", expiring:"持仓管理将在 24 小时内到期",
  expired:"管理已到期，仍有持仓，请核对券商止损并决定是否续管",
  cancel:"挂单未撤销", risk:"持仓风险超限", fill_guard:"成交柱保护待核对",
};

const reasons:Record<string,string>={
  account_execution_disabled:"账户已关闭执行权限",
  TREND_COVERAGE_UNKNOWN:"行情观察中断，暂停入场并补查失效条件",
  TREND_INVALIDATED:"已满足失效条件，不再入场", TREND_MISSED:"已错过入场机会",
  STOP_REPLACE:"挂单目标或止损已变化",
  OPENING_INCOMPLETE:"开市报价序列不完整，需核对",OPENING_SPREAD_UNCERTAIN:"点差异常，穿价顺序待核对",
  OPENING_INVALID:"已到达交易失效边界",OPENING_RETURNED:"价格已返回，错过本次入场",
  OPENING_BEYOND_LIMIT:"越价超过授权上限",OPENING_TOUCHED:"未挂出前已触价",
  OPENING_TIMEOUT:"开市处理窗口已结束",opening_skipped:"未成交，开市机会已结束",
  REDUCTION_PRIORITY:"减仓优先，本次不再加仓",CLOSE_PRIORITY:"清仓优先，跳过重复动作",
  GROUP_EXIT_PRIORITY:"整组退出优先",MANUAL_REDUCTION:"已按手工减仓更新余量，冲突规则停用",
  verified_flat:"券商已确认全部平仓",QUOTE_STALE:"等待有效报价",
  RESULT_UNKNOWN:"回执待核对，请勿重复提交",ALREADY_PROTECTED:"已有止损提供同等或更强保护",
};

function protectionFacts(plan:Plan, event:TradingEvent) {
  const missing="当时未记录";
  const version = typeof event.payload.version === "number" ? event.payload.version : plan.approved_version;
  const step = (version === plan.approved_version ? plan.approved_spec : undefined)?.steps.find(s=>s.condition?.capture);
  const target = event.payload.target_sl ?? event.payload.sl;
  const rows=plan.conditions?.filter(c=>step && c.step_id===step.id && c.version===version &&
    c.evidence.ticket && c.evidence.ticket===event.payload.ticket &&
    typeof target === "string" && c.evidence.protection_sl && price(c.evidence.protection_sl) === price(target) &&
    (c.evidence.breakout_bar?.end ?? Infinity) <= event.observed_at &&
    c.evidence.protection_status === (event.kind==="capture_protection_noop" ? "no_improvement" : "done"));
  type Evidence = NonNullable<Plan["conditions"]>[number]["evidence"];
  const saved = event.payload.protection_evidence as Evidence | undefined;
  const evidence = saved ?? (rows?.length === 1 ? rows[0].evidence : undefined);
  const bar=evidence?.breakout_bar;
  const confirmed=bar?.source_confirmed===true;
  const side=event.payload.side??step?.intent.order_type?.split("_")[0];
  const knownSide=side==="buy" || side==="sell";
  const buy=side==="buy";
  const value=buy?bar?.low:bar?.high;
  const level=knownSide ? (buy?"柱低 ":"柱高 ")+(confirmed&&value!=null?String(value):missing) : "取价方向 "+missing;
  const period=confirmed&&bar.start!=null&&bar.end!=null?displayTime(bar.start,true)+" 至 "+displayTime(bar.end,true):missing;
  const atr=confirmed ? evidence?.breakout_atr : undefined;
  const items=["成交柱 "+period, level+" · ATR14 "+(atr??missing)];
  if (knownSide && confirmed && value!=null && atr && evidence?.protection_sl)
    items.push((buy?"柱低 − 0.3 × ATR14，按最小报价单位向下取整至 ":"柱高 + 0.3 × ATR14，按最小报价单位向上取整至 ")+price(evidence.protection_sl));
  if(evidence?.protection_revision!=null)items.push("保护行情修订 "+evidence.protection_revision);
  return items;
}

function decision(e:TradingEvent, plan:Plan, detail=false){
  const p=e.payload??{};
  const facts:string[]=[];
  const buffer=p.entry_buffer as {side:string;base:string;threshold:string;enabled:boolean;multiplier?:string;period?:number;atr?:string;reference_end:number}|undefined;
  if(buffer){
    facts.push(`参考柱 ${displayTime(buffer.reference_end,true)} · ${buffer.side==="buy"?"高":"低"} ${buffer.base}`);
    facts.push((buffer.enabled?`${buffer.multiplier} × ATR${buffer.period}（${buffer.atr}）`:"无偏移")+" · 门槛 "+buffer.threshold);
  }
  if(e.kind==="rolling_reprice")facts.push("改价至 "+p.price+"，等待券商确认");
  if(e.kind==="rolling_cancel")facts.push("撤单确认前原票仍可能成交");
  if(e.kind==="trend_chase_dispatch")facts.push("触价 "+p.price+" · 最差成交边界 "+p.limit);
  if(e.kind==="market_close_checked"&&p.outcome)
    facts.push(({no_cross:"收盘未越过门槛",hit:"收盘已越过门槛，成交以券商回执为准",waiting:"等待收盘确认",missed:"已错过执行窗口"} as Record<string,string>)[String(p.outcome)]??"已检查");
  if(e.kind==="market_close_checked" && p.close!=null)
    facts.push("收盘 "+p.close+" · 门槛 "+(p.threshold??"待核对")+" · 已观测 "+(p.observed_minutes??"—")+" 分钟");
  if(typeof p.deadline==="number")facts.push("窗口截止 "+displayTime(p.deadline,true));
  if(typeof p.message==="string")facts.push(p.message);
  if(typeof p.code==="string")facts.push(p.code);
  if(e.kind==="plan_expired"&&p.existing_positions_unchanged)
    facts.push("到期未改变券商持仓。仍有余仓请核对止损和续管，原计划已停止执行。");
  if(e.kind==="management_blocked")facts.push("核对原指令和保护状态，再重新审阅计划。");
  if(e.kind==="guard_revalidated")
    facts.push("已确认止损 "+p.current_sl+" · 待收紧至 "+p.target_sl);
  if(e.kind==="protection_waiting")
    facts.push("尚未派发，原窗口内继续核对，不延长至下一根 K 线。");
  if(e.kind==="protection_missed")
    facts.push("本次已超过执行期限，未改止损。请核对持仓，其他规则继续值守。");
  if(["trail_preserved","trail_triggered","protection_frozen","protection_missed"].includes(e.kind) && (p.bar_end || p.once_at)){
    const time=(v:unknown)=>typeof v==="number" ? displayTime(v,true) : "当时未记录";
    if(p.once_at)facts.push(`成交后第 ${p.once_at} 次收盘 · ${time(p.observed_at)} · 最晚 ${time(p.execution_deadline)}`);
    if(p.bar_end){
      const level=p.side==="buy" ? "柱低 "+(p.low??"当时未记录") :
        p.side==="sell" ? "柱高 "+(p.high??"当时未记录") : "取价方向当时未记录";
      facts.push([p.timeframe,"参考柱 "+time(p.bar_end),level].filter(Boolean).join(" · "));
      if(p.atr)facts.push(p.atr_multiplier&&p.atr_period?`${p.atr_multiplier} × ATR${p.atr_period}（${p.atr}）`:"ATR "+p.atr+" · 参数当时未记录");
      else if(p.atr_multiplier===null)facts.push("无 ATR 缓冲");
    }
    facts.push("原止损 "+(p.previous_sl??"当时未记录")+" · 候选 "+(p.stop??"当时未记录"));
    if(e.kind==="trail_preserved")facts.push("候选价未改善保护，保留原止损"+(p.once_at?"，本次检查已结束":""));
    const cmd=e.command_id&&plan.commands.find(item=>item.id===e.command_id);
    if(cmd)facts.push(waitingGuardSnapshot(plan,cmd)?"终端已回执，等待券商快照":phases[cmd.state]??"等待核实回执");
  }
  if(e.kind.startsWith("opening_")){
    if(Array.isArray(p.checks))facts.push(p.checks.length?"等待核验 · "+p.checks.join("、"):"预检通过，派发前再次核验");
    if(typeof p.expected==="number")facts.push("预计开市 "+displayTime(p.expected,true));
    if(typeof p.start==="number")facts.push((p.confirmed_at?"首次恢复交易 ":"预计开市 ")+displayTime(p.start,true));
    if(typeof p.confirmed_at==="number")facts.push("确认 "+displayTime(p.confirmed_at,true));
    else if(Array.isArray(p.candidate))facts.push("收到首笔报价，等待确认 "+displayTime(p.candidate[0],true));
    if(typeof p.window==="number")facts.push("开市处理至 "+displayTime(p.window,true));
    if(typeof p.until==="number"&&(!p.confirmed_at||p.branch==="retest"))facts.push("挂单截止 "+displayTime(p.until,true));
    if(typeof p.order_type==="string")facts.push(p.order_type.split("_").map(s=>s[0]?.toUpperCase()+s.slice(1)).join(" "));
    if(typeof p.lots==="string")facts.push(p.lots+" 手");
    if(typeof p.worst_risk==="string")facts.push("预计风险 "+Number(p.worst_risk).toFixed(2)+" USD");
    if(typeof p.spread==="string")facts.push("点差 "+price(p.spread));
    if(Array.isArray(p.ambiguous))facts.push("异常报价 "+price(p.ambiguous[1])+" / "+price(p.ambiguous[2]));
    const branch:Record<string,string>={market:"市价入场",retest:"回踩挂单",original:"原价挂单",wait:"等待回踩条件"};
    if(branch[String(p.branch)])facts.push(branch[String(p.branch)]);
    const quote=p.last??p.quote;
    if(Array.isArray(quote)) facts.push("Bid "+price(quote[1])+" · Ask "+price(quote[2]));
    if(typeof p.peak==="string")facts.push("最大越价 "+price(p.peak));
    if(typeof p.price==="string")facts.push("参考价 "+price(p.price));
  }
  if (e.kind === "scale_updated") {
    const order = p.scale_order as {ticket?:string; lots?:string; price?:string; sl?:string} | undefined;
    const target = p.scale_target as {price?:string; sl?:string; atr?:string} | undefined;
    if (order?.ticket && order.lots && order.price)
      facts.push("#" + order.ticket + " · " + price(order.lots) + " 手 @ " + price(order.price));
    if (target?.price) facts.push("参考价 " + price(target.price) + (target.sl ? " · SL " + price(target.sl) : ""));
    if (typeof p.used_lots === "string") facts.push("累计加仓 " + price(p.used_lots) + " 手");
  }
  if(e.kind==="initial_stop_superseded"||e.kind==="initial_stop_replaced"){
    if(typeof p.lots==="string")facts.push(price(p.lots)+" 手");
    if(typeof p.sl==="string")facts.push("指令止损 "+price(p.sl));
  }
  if(typeof p.version==="number") facts.push("版本 "+p.version);
  if(e.kind==="plan_control" && p.control==="activate" && p.version===plan.approved_version &&
    plan.approved_entry_summary) facts.push(plan.approved_entry_summary.text);
  if(typeof p.ticket==="string") facts.push("#"+p.ticket);
  if(typeof p.reason==="string"){
    const incident=e.kind==="workflow_issue" || e.kind==="workflow_recovered";
    if(incident && typeof p.message==="string") facts.push(p.message);
    const label=incident ? incidentLabels[p.reason] : reasons[p.reason];
    facts.push(e.kind==="workflow_recovered" ? "已解除此前提醒 · "+(label??p.reason) : label??p.reason);
  }
  if(e.kind==="capture_protection_noop" && typeof p.current_sl==="string" && typeof p.target_sl==="string"){
    facts.push("原止损 "+price(p.current_sl)+"，候选止损 "+price(p.target_sl));
    facts.push("候选价没有收紧风险，本次保留原止损，单次保护检查已结束。");
  }
  if(e.kind==="capture_protection_noop" || e.kind==="capture_protected")
    facts.push(...protectionFacts(plan,e));
  if(e.kind==="capture_protected" && typeof p.sl==="string") facts.push("券商已确认止损 "+price(p.sl));
  if(e.kind==="command_unknown")facts.push("等待按原指令核对，切勿重复提交。");
  const calc=(p.stop_calculation??(detail&&e.kind!=="initial_stop_repriced"&&e.command_id&&
    (plan.timeline?.find(item=>item.command_id===e.command_id&&item.kind==="command_dispatched")?.payload.stop_calculation??
     plan.timeline?.find(item=>item.command_id===e.command_id&&item.kind==="command_accepted")?.payload.stop_calculation))) as
    {timeframe?:string;shift?:number;high?:string;low?:string;start?:number;atr?:string;atr_end?:number;
      sl:string;lots?:string;risk?:string;limit?:string}|undefined;
  if(calc){
    facts.push((e.kind==="initial_stop_repriced"?"重算止损 ":"初始止损 ")+calc.sl+" · "+(calc.lots??"—")+" 手");
    if(calc.start)facts.push([calc.timeframe,"偏移 "+calc.shift,displayTime(calc.start,true),"高 "+calc.high,"低 "+calc.low].join(" · "));
    if(calc.atr)facts.push("ATR "+calc.atr+(calc.atr_end?" · 截至 "+displayTime(calc.atr_end,true):""));
    if(calc.risk)facts.push("预计风险 "+Number(calc.risk).toFixed(2)+" USD"+(calc.limit?" · 预算 "+calc.limit+" USD":""));
  }
  return facts;
}

const warnings = new Set(["protection_missed", "command_unknown", "command_rejected", "management_blocked", "protection_changed", "capture_protection_noop"]);

type PendingGroup = { rules: RuleFact[]; step?: Step };

function pendingGroups(pending: RuleFact[], plan: Plan): PendingGroup[] {
  const spec = plan.approved_spec ?? plan.spec;
  const groups = new Map<string, PendingGroup>();
  for (const rule of pending) {
    const step = spec.steps.find(item => item.id === rule.step_id);
    const key = JSON.stringify({
      module: step?.module ?? rule.module,
      condition: step?.condition ?? [rule.side, rule.comparison, rule.level, rule.trigger_kind, rule.exit_condition],
      action: step?.intent.action,
      sl_policy: step?.intent.sl_policy,
      original_fraction: step?.intent.original_fraction,
      close_remaining: step?.intent.close_remaining,
    });
    const group = groups.get(key);
    if (group) group.rules.push(rule);
    else groups.set(key, { rules: [rule], step });
  }
  return [...groups.values()];
}

function groupAction(group: PendingGroup, plan: Plan): string {
  if (group.rules.length === 1) return ruleAction(group.rules[0], plan);
  const positions = new Set(group.rules.map(rule => rule.position_id || rule.ticket).filter(Boolean));
  const count = positions.size || group.rules.length;
  const action = group.step?.intent.action;
  if (action === "close") {
    const lots = group.rules.map(rule => Number(rule.close_lots));
    if (lots.every(Number.isFinite))
      return `平仓 ${displayDecimal(lots.reduce((sum, value) => sum + value, 0).toFixed(10), 2)} 手 · ${count} 笔`;
    return `平掉 ${count} 笔余仓`;
  }
  if (action === "modify") return `调整 ${count} 笔持仓保护`;
  if (action === "cancel") return `撤销 ${count} 笔挂单`;
  if (action === "open") return `${group.step?.module === "add" ? "加仓" : "入场"} · ${count} 笔`;
  return `按共同条件处理 ${count} 笔持仓`;
}

function checkSummary(plan: Plan): string | undefined {
  const status = plan.supervision?.status;
  const entry = plan.approved_spec?.steps[0];
  const state = plan.conditions?.find(c=>c.version===plan.approved_version && c.step_id===entry?.id)?.evidence;
  if (entry?.condition?.signal && state?.next_check && !state.frozen_trigger &&
      (status==="watching" || status==="waiting") && !plan.commands.some(c=>c.version===plan.approved_version && c.step_id===entry.id))
    return (state.input_waiting?"下次重试 ":"下次评估 ")+displayLocalTime(state.next_check);
  if (status === "watching" || status === "waiting")
    return "持续监控，行情或计划事件到达后检查";
  if (status === "interrupted") return "值守恢复后继续检查";
  if (status === "unknown" || status === "pending") return "核对当前指令后继续检查";
  return undefined;
}

function CheckTimes({ plan }: { plan: Plan }) {
  const check = plan.supervision;
  if (!check) return null;
  const next = checkSummary(plan);
  if (check.last_checked_at == null && check.last_evaluated_at == null && !next) return null;
  const sameTime = check.last_checked_at != null && check.last_checked_at === check.last_evaluated_at;
  return <span className="plan-watch-checks">
    {sameTime && <small>最近检查与评估 {displayLocalTime(check.last_checked_at!)}</small>}
    {!sameTime && check.last_checked_at != null && <small>最近检查 {displayLocalTime(check.last_checked_at)}</small>}
    {!sameTime && check.last_evaluated_at != null && <small>最近评估 {displayLocalTime(check.last_evaluated_at)}</small>}
    {next && <small>{next}</small>}
  </span>;
}

export default function PlanWatchTimeline({ plan, openEvent, openRule, openRules }: {
  plan: Plan; openEvent(id: string): void; openRule(params: URLSearchParams): void; openRules(): void;
}) {
  const pending = waitingRules(plan);
  const groups = pendingGroups(pending, plan);
  const events = (plan.timeline ?? []).filter(event => Number.isFinite(event.observed_at) &&
    (event.kind !== "scale_updated" || scaleLabel(event))).slice()
    .sort((left, right) => right.observed_at - left.observed_at);
  const hasCheckTimes = plan.supervision?.last_checked_at != null || plan.supervision?.last_evaluated_at != null;

  return <section className="plan-watch-section" aria-label="值守记录">
    <header className="plan-watch-heading"><h3>值守时间线</h3><small>{displayOffset()}</small></header>
    <div className="plan-watch-progress plan-detail-card">
      <ol className="plan-event-list">
      {groups.map((group, index) => <li key={group.rules.map(rule => rule.step_id + ":" + (rule.position_id || rule.ticket)).join("|")}>
        <button className="plan-event-row" data-tone="next"
          onClick={() => group.rules.length === 1 ? openRule(ruleQuery(group.rules[0])) : openRules()}>
          <Target size={18} aria-hidden="true"/><span>
            <small>{index === 0 ? "下一步" : "另一项待执行条件"}</small>
            <b>{groupAction(group, plan)}</b>
            <small>{ruleCondition(group.rules[0])}</small>
            {index === 0 && <CheckTimes plan={plan} />}
          </span><ChevronRight size={16} aria-hidden="true"/>
        </button>
      </li>)}
      {events.map(event => {
        const warning = (event.kind==="workflow_issue" && !verifiedEvents.has(String(event.payload.reason))) || warnings.has(event.kind) || (event.kind === "scale_updated" &&
          (event.payload.status === "needs_review" || ["PARTIAL_FILL", "FILL_REVIEW", "REJECTED", "COVERAGE_UNKNOWN"].includes(String(event.payload.reason))));
        const Icon = warning ? CircleAlert : CircleCheck;
        const facts = decision(event, plan);
        return <li key={event.id}><button className="plan-event-row" data-tone={warning ? "review" : "done"}
          onClick={() => openEvent(event.id)}>
          <Icon size={18} aria-hidden="true"/><span>
            <time>{displayLocalTime(event.observed_at)}</time><b>{eventLabel(event, plan)}</b>
            {facts[0] && <small>{facts[0]}</small>}
          </span><ChevronRight size={16} aria-hidden="true"/>
        </button></li>;
      })}
      </ol>
      {!events.length && !groups.length && <p className="plan-sheet-muted">暂无执行记录</p>}
      {!groups.length && hasCheckTimes && <CheckTimes plan={plan} />}
    </div>
  </section>;
}

export function PlanEventDetail({ plan, params, openPlan }: { plan: Plan; params: URLSearchParams; openPlan(id: string): void }) {
  const commandId = params.get("command");
  const eventId = params.get("id");
  const event = eventId ? plan.timeline?.find(item => item.id === eventId) :
    commandId ? plan.timeline?.filter(item => item.command_id === commandId).sort((left, right) => right.observed_at - left.observed_at)[0] : undefined;
  const command = plan.commands.find(item => item.id === (event?.command_id ?? commandId));
  const linkedPlan = event && (event.kind === "position_received" || event.kind === "position_transferred") ?
    event.payload.to_plan === plan.id ? event.payload.from_plan : event.payload.to_plan : undefined;
  const result = command?.result;
  const order = (result?.remaining_order ?? result?.order) as Record<string, unknown> | undefined;
  const ticket = order?.ticket ?? result?.ticket;
  const fillPrice = order?.close_price ?? order?.open_price ?? result?.price;
  const facts = event ? decision(event, plan, true) : [];
  if (!event && !command) return <section className="plan-detail-card" role="status">
    <h3>未找到关联凭证</h3><p>可以返回查看计划和现有记录。</p>
  </section>;
  return <div className="mobile-trading plan-rule-evidence">
    <section className="plan-detail-card">
      <h3>{event ? eventLabel(event, plan) : "执行指令"}</h3>
      {event && <small>{displayTime(event.observed_at, true)}</small>}
      {facts.map(text => <p key={text}>{text}</p>)}
      {typeof linkedPlan === "string" && linkedPlan !== plan.id &&
        <Button variant="outline" onClick={() => openPlan(linkedPlan)}>查看关联计划</Button>}
    </section>
    {command && <section className="plan-detail-card">
      <h3>原指令与回执</h3>
      <p>{actions[command.payload.action]} · {waitingGuardSnapshot(plan,command)?"等待券商快照":phases[command.state] ?? command.state}</p>
      {command.state === "unknown" && <p>等待按原指令核对，切勿重复提交。</p>}
      <p className="trading-hash">{command.id}</p>
      <dl className="mobile-facts">
        <div><dt>执行步骤</dt><dd>{command.step_id}</dd></div>
        {command.payload.ticket && <div><dt>券商票号</dt><dd>#{command.payload.ticket}</dd></div>}
        {command.payload.sl && <div><dt>目标止损</dt><dd>{command.payload.sl}</dd></div>}
        {typeof ticket === "string" && <div><dt>回执票号</dt><dd>#{ticket}</dd></div>}
        {typeof fillPrice === "string" && <div><dt>回执价格</dt><dd>{fillPrice}</dd></div>}
        {typeof order?.sl === "string" && <div><dt>回执止损</dt><dd>{price(order.sl)}</dd></div>}
      </dl>
    </section>}
  </div>;
}
