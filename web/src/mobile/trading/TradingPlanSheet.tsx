import PlanValidation from "./PlanValidation";
import { useTradingEnvironment } from "./environment";
import PlanNextCard from "./PlanNextCard";
import {WatchCard,notificationStatus} from "./WatchCard";
import {OrderProgress} from "./OrderParts";
import {stopText} from "./CandleStopFields";
import { openingSummary } from "./opening";
import {useStatusExplanation} from "./PlanStatusHelp";
import {historyLabel} from "./planStatus";
import PlanVersions from "./PlanVersions";
import {ScaleReview} from "./ScalePolicyEditor";
import ExitQueueReview, { type ExitQueue } from "./ExitQueueReview";
import { protectionName, stopSummary } from "./StopFields";
import { entryEstimate, useEntryRemaining } from "./entryReview";
import { restoreEntry } from "./entryDraft";
import CompletedPlan from "./CompletedPlan";
import type { PlanHistory } from "./PlanHistoryPanel";
import PlanHoldings from "./PlanHoldings";
import { captureText, confirmInitial } from "./trading";
import ManualReview, { requiresImpactCheck } from "./ManualReview";
import type { ManualImpact, PendingAmendment, TradingSession } from "./trading";
import {ScaleSummary,ScaleProgress} from "./ScaleSummary";
import PlanOverview, { AllocationSummary, PlanDetailLinks, PlanRuleDetail, PortionList } from "./PlanOverview";
import ExitReceipts from "./ExitReceipts";
import PlanTemplates from "./PlanTemplates";
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { PlanPage } from "./planRoute";
import MobileSheet from "../MobileSheet";
import { Archive, ArrowRightLeft, BookOpen, ChevronRight, Layers, Pencil, ListChecks, Pause, Play, TriangleAlert, Unlink, type LucideIcon } from "lucide-react";
import {parseHealth} from "../health";
import { ApiError, errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { MobileConfirm } from "../WatchOverlays";
import { displayTime } from "../displayTime";
import { decimalPlaces, displayDecimal, price } from "./format";
import PlanAdjustment from "./PlanAdjustment";
import { triggerNames } from "./PositionRules";
import TradingDisclosure from "./TradingDisclosure";
import PlanWatchTimeline, { PlanEventDetail } from "./PlanWatchTimeline";
import { canArchiveExpiredPlan, draftDeadline, isDeferredEntryDraft, isMarketEntryDraft, isUnboundManagement, isUnapprovedDraft, minuteWarning, planPresentation, versionNote, singleEntryReceipt } from "./planPresentation";
import { actions, orderTypes, phases, type CaptureSource, type Order, type Plan, type ReleaseReview, type Spec, type Step } from "./trading";

const reasons: Record<string, string> = {
  CAPTURE_EVIDENCE_GAP: "行情观测有缺段，无法确认首次突破",
  SPREAD_LIMIT: "等待点差回落", RESULT_UNKNOWN: "等待券商核对回执", QUOTE_STALE: "等待有效报价",
  PENDING_DISTANCE: "等待满足挂单距离", PROTECTION_DISTANCE: "等待满足保护距离", DEPENDENCY_PENDING: "等待订单同步",
  ANALYSIS_INPUT_PENDING: "等待行情确认", market_chase_limit: "已超过追入上限，本次未入场",
  trigger_candle_unavailable: "成交时间待核对，保留原止损", pending_cancel_failed: "撤单未确认，请核对券商挂单",
  manual_pending_order_conflict: "挂单已变更", pending_order_missing: "挂单去向待核对",
  manual_position_protection_conflict: "持仓止损已变更", POSITION_UNVERIFIED: "等待核实是否平仓",
  capture_quote_mapping_deviation: "行情源与券商价格偏差过大", protection_modify_failed: "保护修改未确认",
  protection_receipt_snapshot_mismatch: "止损与回执不符", entry_command_failed: "入场失败，请核对券商回执",
};
function conditionText(step: Spec["steps"][number]) {
  const c = step.condition;
  if (c?.signal) {
    const {basis,timeframe,direction,multiplier}=c.signal;
    const above=direction==="above";
    if (basis==="trend" || basis==="sma20_v1")
      return `${timeframe} 收盘${above?"上穿":"下穿"}${basis==="trend"?"趋势线":"SMA20"}`;
    if (step.intent.order_type?.endsWith("_stop"))return `${timeframe} 偏移 ${multiplier} ATR${c.signal.offset_atr_period??14} 后挂单`;
    return `${timeframe} 收盘${above?"高于":"低于"} ${step.intent.price}`;
  }
  if (c?.managed_exit) {
    const {candle,execute_at,after_bars,below_r,window_minutes}=c.managed_exit;
    const p=c.managed_exit.protection,b=c.managed_exit.boundary;
    const duration=step.exit_window_seconds ? "窗口 "+step.exit_window_seconds+" 秒":undefined;
    if(c.managed_exit.drawdown_r)return c.threshold+"R 启动 · 回撤 "+c.managed_exit.drawdown_r+"R · "+duration;
    if (p) return [candle?.timeframe,p.start==="immediate"?"立即启动":p.start==="r"?`盈利达到 ${c.threshold}R`:
      `价格 ${p.start==="above"?"≥":"≤"} ${c.threshold}`,stopSummary(p),p.once_at?"最晚在指定收盘后 30 分钟内执行，超时需核对":candle?"30 分钟内":"30 秒内"].filter(Boolean).join(" · ");
    if (b) return [candle?.timeframe,b.basis==="trend"?"趋势线":b.basis==="price"?b.price:"SMA9",
      b.direction==="above"?"向上":"向下",{touch:"触线",cross:"盘中穿越",close:"收盘确认",retest:`确认后 ${b.retest_bars??3} 根内回踩`}[b.confirmation],
      b.stop==="entry"?"移至入场价":b.stop==="fixed"?"收紧至 "+b.target:b.stop==="lock"?`锁定 ${b.target}R`:
        step.module==="add"?"市价加仓":"市价退出",duration??(b.confirmation==="close"?step.module==="add"?"5 分钟内":"30 分钟内":"30 秒内")].filter(Boolean).join(" · ");
    return [candle?.timeframe,triggerNames[c.kind],c.threshold,execute_at && displayTime(execute_at),
      after_bars && `第 ${after_bars} 根`,below_r && `低于 ${below_r}R`,
      duration??`窗口 ${window_minutes ?? 30} 分钟`].filter(Boolean).join(" · ");
  }
  if (c && ["at_or_above","at_or_below"].includes(c.kind)) {
    const r = c.source === "mt4_r_v1";
    return `${r ? "盈利" : "平仓侧价格"} ${c.kind === "at_or_above" ? "≥" : "≤"} ${c.threshold}${r ? "R" : ""}`+(step.exit_window_seconds?" · 窗口 "+step.exit_window_seconds+" 秒":"");
  }
  return [triggers[c?.kind || "immediate"] || c?.kind, c?.threshold, c && c.kind !== "immediate" && c.source].filter(Boolean).join(" ");
}

const triggers: Record<string, string> = { immediate: "立即执行", cross_above: "上穿", cross_below: "下穿", expiry: "到期", drawing_cross: "穿越画线" };

function stepActionText({intent, condition, cancel_entry_remainder}: Step) {
  const policy = condition?.managed_exit?.protection;
  if (policy) return protectionName(policy);
  if (intent.action === "modify" && intent.tp != null) return Number(intent.tp) ? "设置券商止盈" : "清除券商止盈";
  if (intent.sl_policy === "confirmed_trail_v1") return "移动保护";
  if (intent.sl_policy === "entry_break_even_v1") return "移至保本";
  if (intent.original_fraction) return "部分平仓";
  if (intent.close_remaining) return cancel_entry_remainder?"平全部余仓并撤销首仓余单":"平全部余仓";
  return actions[intent.action];
}

export function PlanSummary({ spec, remaining, showTitle = true }: { spec: Spec; remaining?:string; showTitle?: boolean }) {
  const touch=spec.entry_policy?.mode==="touch_v1";
  const entryTypeLabel = (step: Step) => {
    return orderTypes.find(t => t.value === step.intent.order_type)?.label || step.intent.order_type;
  };
  return <section className="trading-summary">
    {showTitle && <h3>{spec.title}</h3>}
    {touch&&<>
      <p>长期有效（GTC） · 券商触价挂单 · 请求 {spec.entry_policy?.parts} 份</p>
      <p>手数不足时按可拆份数下单。部分成交后不补单，余单仍可能成交。断线期间仍可能按旧价成交。</p>
      <NotificationStatus authorized={!!spec.notify_ntfy}/>
    </>}
    {(spec.opening_policy_v3??spec.opening_policy_v2) && <p>开市策略 · {openingSummary((spec.opening_policy_v3??spec.opening_policy_v2)!)}</p>}
    <dl className="mobile-facts">{spec.entry_deadline && <div><dt>停止新入场</dt><dd>{displayTime(spec.entry_deadline)}{remaining && <><br/>{remaining}</>}</dd></div>}<div><dt>{touch?"持仓管理":spec.entry_deadline ? "持仓管理截止" : spec.steps.some(s => s.condition?.capture) ? "停止新入场" : "有效至"}</dt><dd>{spec.management_end==="until_flat"?"至全部平仓":displayTime(spec.expires_at)}</dd></div>
      <div><dt>账户累计风险上限</dt><dd>{spec.max_account_risk_usd} USD</dd></div></dl>
    {spec.add_deadline && <p>加仓截止 {displayTime(spec.add_deadline)} · 最多 {spec.max_adds} 次 · 组上限 {spec.group_budget_usd} USD</p>}
    {spec.steps.filter(step => step.intent.action === "close").length > 1 && <p>退出同时触发时按下列顺序，以上一步券商确认后的余量为准。</p>}
    {spec.steps.map((step, index) => step.condition?.scale?<ScaleSummary step={step} key={step.id}/>:<section className="trading-step" key={step.id}>
      {step.intent.protection_policy === "explicit_clear_sl_demo_v1" && <p role="alert">此旧计划要求清除止损，已禁止执行。</p>}
      {!step.condition?.capture && <h4><span>{index + 1}</span>{spec.split_entry && index < 2
        ? (index === 0 ? "券商止盈票" : "余量票") : stepActionText(step)} · {step.intent.symbol}</h4>}
      <dl className="mobile-facts">
        {step.condition?.signal && <>
          <div><dt>入场依据</dt><dd>{step.condition.signal.timeframe} · 自建行情 · {step.condition.signal.basis==="trend"?"趋势线":step.condition.signal.basis==="sma20_v1"?"SMA20":"基准价 "+step.condition.signal.base}</dd></div>
          {step.condition.signal.multiplier && <div><dt>价格偏移</dt><dd>{step.condition.signal.multiplier} × ATR{step.condition.signal.offset_atr_period??14}{step.condition.signal.reference?.atr && " · "+step.condition.signal.reference.atr}</dd></div>}
          {step.condition.signal.reference?.evidence && <div><dt>参考柱收盘</dt>
            <dd>{displayTime(step.condition.signal.reference.evidence.end)}</dd></div>}
          {step.condition.signal.trend_pending_v1 && <>
            <div><dt>错过处理</dt><dd>{{wait:"等待重新满足",end:"错过即结束",chase:"有限追入"}[step.condition.signal.trend_pending_v1.missed]}
            {step.condition.signal.trend_pending_v1.missed==="chase" && ` · 最多 ${step.condition.signal.trend_pending_v1.max_chase_r}R · ${step.condition.signal.trend_pending_v1.window_minutes} 分钟`}</dd></div>
            {step.condition.signal.trend_pending_v1.invalidation && <div><dt>失效</dt><dd>
              {step.condition.signal.trend_pending_v1.invalidation.timeframe??"盘中"} {step.condition.signal.trend_pending_v1.invalidation.direction==="above"?"≥":"≤"} {step.condition.signal.trend_pending_v1.invalidation.price}</dd></div>}
            <div><dt>撤换风险</dt><dd>断线、冻结或撤换期间原票仍可能成交，跳空可超出预计风险。</dd></div>
          </>}
          <div><dt>执行条件</dt><dd>{step.condition.signal.trend_pending_v1?"滚动挂单 · 券商触价":step.intent.order_type?.endsWith("_stop") ? "券商触价" :
            step.condition.signal.basis && step.condition.signal.basis!=="price" ?
            `收盘${step.condition.signal.direction==="above"?"上穿":"下穿"}后市价执行 · ${step.condition.signal.window_minutes} 分钟内` :
            `收盘${step.condition.signal.direction==="above"?"高于":"低于"} ${step.intent.price} 后市价执行 · ${step.condition.signal.window_minutes} 分钟内 · 最多追入 ${step.condition.signal.max_chase_atr} ATR14`}</dd></div>
        </>}
        {step.module==="add"&&<div><dt>同向加仓</dt><dd>{step.requires_break_even?"仅原仓保本后":"无需保本"} · {step.intent.sizing==="risk_budget_usd_v1"?"按风险计算，上限见数量":"固定手数"}</dd></div>}
        {touch&&step.intent.close_remaining?<div><dt>首仓剩余挂单</dt><dd>{step.cancel_entry_remainder?"触发全平时同时请求撤单。撤单前新成交不追加平仓。":"不撤销，仍可能成交"}</dd></div>:
          !!step.targets?.length&&<div><dt>退出范围</dt><dd>{touch?"首仓全部已成交票":"整组 · 最多 "+step.targets.length+" 笔"}</dd></div>}
        {!step.condition?.capture && step.intent.order_type && <div><dt>方向</dt><dd>{entryTypeLabel(step)}</dd></div>}
        <div><dt>{step.intent.sizing === "risk_budget_usd_v1" ? "手数上限" : "数量"}</dt><dd>{step.portions?`平 1 份 · 共 ${step.portions} 份 · 末份清余量`:step.intent.original_fraction?.includes("/")?"原仓 "+step.intent.original_fraction:step.intent.close_remaining ? "全部已核实余仓" : step.intent.original_fraction ? `原始仓位的 ${Number(step.intent.original_fraction) * 100}%（按最小步长向下取整）` : step.intent.lots ? `${step.intent.lots} 手` : "保持原数量"}</dd></div>
        {step.module === "protection" && step.intent.tp != null && <div><dt>券商止盈</dt><dd>{Number(step.intent.tp) ? `${step.intent.tp} · 整张票全部余仓` : "清除"} · 保留现有止损</dd></div>}
        {step.retain_broker_tp && <div><dt>券商止盈</dt><dd>保留已有 TP</dd></div>}
        {step.target_lots && <div><dt>每笔手数</dt><dd>{Object.values(step.target_lots).map(v=>`${price(v)} 手`).join(" / ")}</dd></div>}
        {step.intent.original_fraction && <div><dt>分批手数不足</dt><dd>{step.intent.small_share_policy === "close_remaining" ? "本步骤平全部余仓" : "跳过本次入场"}</dd></div>}
        {step.condition?.drawing && <div><dt>画线退出</dt><dd>{step.condition.drawing.alert_id} · v{step.condition.drawing.version} · {step.condition.drawing.mode === "close" ? "收盘" : "盘中"}</dd></div>}
        {(step.intent.position_step || step.intent.ticket) && <div><dt>订单</dt><dd>{step.intent.position_step ? spec.attached ? `#${spec.attached.ticket}` : spec.external?.[step.intent.position_step] ?
            "#"+spec.external[step.intent.position_step].ticket : spec.positions?.[step.intent.position_step] ?
              "持仓 "+(Object.keys(spec.positions).indexOf(step.intent.position_step)+1) : `跟踪入场步骤 ${step.intent.position_step}` : step.intent.ticket}</dd></div>}
        {step.condition?.signal?.quality?.policy==="unverified" ? <div><dt>参考价</dt><dd>待核验</dd></div> : step.intent.price != null && <div><dt>价格 / 市价参考</dt><dd>{step.intent.price}</dd></div>}
        {step.condition?.capture ? <>
          <div><dt>{step.condition.capture.trigger==="close"?"收盘确认":"滚动挂单"}</dt><dd>{step.condition.capture.timeframe} {captureText(!!step.intent.order_type?.startsWith("buy"),step.condition.capture.entry_offset_v1)}</dd></div>
          <div><dt>初始止损</dt><dd>{step.initial_stop_v1?stopText(step.initial_stop_v1,step.intent.order_type==="buy_stop"):step.capture_fixed_sl??(step.intent.order_type==="buy_stop"?"前低 − 0.3 × ATR14":"前高 + 0.3 × ATR14")}</dd></div>
          {!touch&&<div><dt>最大追入</dt><dd>{step.condition.capture.max_chase_atr} × ATR14</dd></div>}
          {(spec.schema_version!==2||step.condition.capture.protect_fill)&&<div><dt>原成交柱保护</dt><dd>{step.intent.order_type==="buy_stop"?"成交柱低点 − 0.3 ATR14（只收紧）":"成交柱高点 + 0.3 ATR14（只收紧）"}</dd></div>}
          <div><dt>止盈</dt><dd>{step.intent.tp || "未设置"}</dd></div>
          <div><dt>日界线</dt><dd>{step.condition.capture.calendar === "ny17" ? "纽约 17:00" : "UTC 00:00"}</dd></div>
        </> : !step.intent.position_step && <div><dt>止损 / 止盈</dt><dd>{step.initial_stop_v1?stopText(step.initial_stop_v1,!!step.intent.order_type?.startsWith("buy")):step.intent.sl === "0" ? "清除" : step.intent.sl ?? "保持"} / {step.intent.tp === "0" ? "清除" : step.intent.tp ?? (step.intent.action === "open" ? "未设置" : "保持")}</dd></div>}

        <div><dt>单步风险上限</dt><dd>{step.intent.max_loss_usd} USD</dd></div>
        {!step.condition?.capture && !step.condition?.signal && <div><dt>触发</dt><dd>{conditionText(step)}</dd></div>}
        {step.exit_offset && <div><dt>冻结门槛</dt><dd>{step.exit_offset.base} {step.condition?.kind.endsWith("above")?"+":"−"} {step.exit_offset.multiplier} × {step.exit_offset.timeframe} ATR14（{step.exit_offset.reference?.atr}）→ {step.condition?.threshold}</dd></div>}
        {step.after && <div><dt>前置步骤</dt><dd>{step.after}</dd></div>}
        {step.condition?.dynamic && <>
          <div><dt>自建来源 / 修订</dt><dd>{step.condition.dynamic.composite_id} / {step.condition.dynamic.revision_id}</dd></div>
          <div><dt>动态阈值</dt><dd>{step.condition.dynamic.boundary} {step.condition.dynamic.direction === "above" ? "+" : "−"} 0.3 × H4 ATR14 · {step.condition.dynamic.calendar}</dd></div>
          <div><dt>止损向外缓冲</dt><dd>{step.condition.dynamic.stop_buffer || "0"}</dd></div>
          <div><dt>根部冻结</dt><dd>{step.condition.dynamic.root_policy === "submit_observed_h4_demo_v1" ? "提交时已观察 H4 高低点" : "批准的固定止损"}</dd></div>
        </>}
        {step.intent.sizing === "risk_budget_usd_v1" && <div><dt>手数规则</dt><dd>按风险向下取整</dd></div>}
        {step.module === "protection" && step.intent.sl && <div><dt>保护止损</dt><dd>仅收紧至 {price(step.intent.sl)}</dd></div>}
        {step.intent.sl_policy === "entry_break_even_v1" && <div><dt>止损规则</dt><dd>实际入场价，仅收紧（未扣费用）</dd></div>}
      </dl>
      <TradingDisclosure title="执行细节"><dl className="mobile-facts">
        <div><dt>步骤标识</dt><dd>{step.id}</dd></div>
        {step.module==="entry" && !step.condition?.capture && /_(stop|limit)$/.test(step.intent.order_type??"")
          ? <div><dt>最大提交点差</dt><dd>{step.intent.max_spread} · 仅挂单</dd></div>
          : <div><dt>最大点差 / 偏离</dt><dd>{step.intent.max_spread} / {step.intent.max_deviation}</dd></div>}
        <div><dt>合约版本</dt><dd>{step.intent.rule_version}</dd></div>
      </dl></TradingDisclosure>
    </section>)}
    {spec.attached && <p className="more-description">R 以接管时的入场价与止损距离计算。到期停止管理，保留券商已有止损。</p>}
    {!touch&&spec.steps.some(s => s.condition?.capture) && <p className="more-description">只入场一次。无券商到期支持时，离线期间挂单可能继续有效。</p>}
    <p className="more-description">{spec.notify_ntfy ? "按交易告警设置推送。" : "仅记录事件。"}成交价与实际损失以券商回报为准。</p>
  </section>;
}

function PlanReviewFacts({ spec }: { spec: Spec }) {
  const entry = spec.steps.find(step => step.intent.action === "open");
  const intent = entry?.intent;
  const capture = entry?.condition?.capture;
  const type = orderTypes.find(t => t.value === intent?.order_type)?.label;
  const management = [...new Set(spec.steps.filter(step => step.intent.action !== "open").map(step => stepActionText(step)))];
  if (capture && (spec.schema_version!==2 || capture.protect_fill)) management.unshift("成交柱收盘后检查一次保护止损");
  return <dl className="plan-sheet-facts">
    {entry && intent && <div><dt>入场条件</dt><dd>{capture ? `${capture.timeframe} ${captureText(!!intent.order_type?.startsWith("buy"),capture.entry_offset_v1)} · ${capture.trigger==="close"?"收盘确认后市价执行":"滚动挂单"}` :
      [type, conditionText(entry), intent.price && `参考价 ${price(intent.price)}`].filter(Boolean).join(" · ")}</dd></div>}
    {(spec.opening_policy_v3??spec.opening_policy_v2) && <div><dt>开市策略</dt><dd>{openingSummary((spec.opening_policy_v3??spec.opening_policy_v2)!)}</dd></div>}
    {spec.attached && <div><dt>接管持仓</dt><dd>{spec.attached.symbol} · #{spec.attached.ticket}</dd></div>}
    {intent && (capture || intent.sl || entry?.initial_stop_v1) && <div><dt>初始止损</dt><dd>{entry?.initial_stop_v1?stopText(entry.initial_stop_v1,!!intent.order_type?.startsWith("buy")):entry?.capture_fixed_sl??(capture ? (intent.order_type==="buy_stop"?"前低 − 0.3 × ATR14":"前高 + 0.3 × ATR14") : price(intent.sl))}</dd></div>}
    {!!management.length && <div><dt>管理动作</dt><dd>{management.join(" · ")}</dd></div>}
    <div><dt>风险上限</dt><dd>{price(spec.max_account_risk_usd)} USD</dd></div>
    {spec.entry_policy?.mode==="touch_v1" ? <div><dt>长期有效（GTC）</dt><dd>请求 {spec.entry_policy.parts} 份 · 管理至全部平仓</dd></div> :
      <div><dt>{capture || spec.entry_deadline ? "停止新入场" : "有效至"}</dt><dd>{displayTime(spec.entry_deadline || spec.expires_at)}</dd></div>}
    {spec.entry_deadline && <div><dt>持仓管理截止</dt><dd>{spec.management_end==="until_flat"?"至全部平仓":displayTime(spec.expires_at)}</dd></div>}
  </dl>;
}

function PlanBrokerOrders({ review, openOrder }: { review: NonNullable<Plan["broker_review"]>; openOrder(order: Order): void }) {
  return <section className="plan-broker-orders" aria-label="关联券商订单">
    <h3>关联券商订单 <small>{review.orders.length} 笔</small></h3>
    {review.orders.map(order => <Button type="button" variant="outline" key={order.ticket} onClick={() => openOrder(order)}>
      <span><strong>{order.symbol} · {order.status === "pending" ? "挂单" : "持仓"}</strong>
        <small>#{order.ticket} · {order.order_type.replaceAll("_", " ")} {displayDecimal(order.lots, Math.max(2, decimalPlaces(order.lots)))} 手</small>
        <small>SL {Number(order.sl) ? price(order.sl) : "未设"} · TP {Number(order.tp) ? price(order.tp) : "未设"}</small></span>
      <ChevronRight aria-hidden="true" />
    </Button>)}
  </section>;
}

const splitPhases: Record<string,string> = { waiting:"待发送", accepted:"待发送", dispatched:"等待券商确认",
  executing:"等待券商确认", unknown:"待核对", unverified:"等待券商快照", pending:"已挂单", filled:"已成交",
  rejected:"已拒绝", expired:"已过期", skipped:"未发送", needs_review:"待核对", cancelling:"待撤单确认",
  cancelled:"已撤单", closed:"已平仓" };
const splitReasons: Record<string,string> = { SPLIT_FIRST_FAILED:"首张票失败", ENTRY_DEADLINE:"已超过入场期限",
  DEVIATION_LIMIT:"报价超出批准偏差", MARGIN_LIMIT:"可用保证金不足", ACCOUNT_RISK_LIMIT:"超过账户风险限额",
  entry_command_failed:"券商拒绝入场", expiry_cancellation_failed:"撤单未获确认" };

function ManagementRow({icon: Icon, title, hint, danger, disabled, onClick}: {
  icon: LucideIcon; title: string; hint?: string; danger?: boolean; disabled?: boolean; onClick(): void;
}) {
  return <button type="button" aria-label={title} disabled={disabled} onClick={onClick} data-danger={danger}>
    <Icon size={19}/><span>{title}{hint && <small>{hint}</small>}</span><ChevronRight size={16}/>
  </button>;
}

import EntryWatch from "./EntryWatch";

export default function TradingPlanSheet({ account, demo, instruments, cached,online,page,params,footer,sourceNames,replay,holdingExpansion,holdingKey,back,navigate,currency, exitSources, openPlan, manage, editDraft, accountLabel, accountIdentity, accountId, plan, disabled, draftDisabled, changed, updated, busyChanged, dirtyChanged, openOrder, openLogs, session }: {
  account:import("./trading").Account;demo:boolean;instruments?:{symbol:string;tick_size?:string}[];cached?:boolean;online:boolean;page:PlanPage; params: URLSearchParams; sourceNames: Record<string, string>; footer: HTMLDivElement | null; back():void; navigate(page:PlanPage, params?: URLSearchParams):void; currency:string; openPlan(id:string):void; manage?(action:"edit"|"review"|"join"|"transfer",ticket?:string):void; accountLabel: string; accountIdentity: React.ReactNode; accountId: string; plan: Plan; disabled: boolean; draftDisabled: boolean; changed(): void; updated(plan: Plan): void; busyChanged?(busy: boolean): void; dirtyChanged?(dirty: boolean): void; openOrder(order: Order): void; openLogs(): void;
  editDraft(plan: Plan): void;
  replay?: PlanHistory;
  holdingExpansion: Map<string, boolean>;
  holdingKey: string;
  session: TradingSession;
  exitSources?:Record<string,CaptureSource>;
}) {
  const { trading, virtual, startLabel, now: businessNow } = useTradingEnvironment();
  const [retry,setRetry]=useState<Awaited<ReturnType<typeof trading.reviewPortion>>>();
  const [release,setRelease]=useState<ReleaseReview>();
  const [impact,setImpact]=useState<ManualImpact>();
  const [accepted,setAccepted]=useState<string>();
  const checked=!!impact?.impact_digest && accepted===impact.impact_digest;
  const needsCheck=requiresImpactCheck(impact)&&!checked;
  const historyPanel=useRef<HTMLElement>(null);
  const brokerList=useRef<HTMLDetailsElement>(null);
  const entryPanel=useRef<HTMLDivElement>(null);
  const initialReviews=useRef<Record<string,string>>({});
  const [busy, setBusy] = useState(false), [error, setError] = useState("");
  const [archiveConfirm, setArchiveConfirm] = useState(false);
  const [voidConfirm, setVoidConfirm] = useState(false);
  const [quoteNotice, setQuoteNotice] = useState("");
  const keys = useRef<Record<string, string>>({});
  async function act(name: string, fn: (key: string) => Promise<unknown>, draftAction = false) {
    if (busy || (draftAction ? draftDisabled : disabled)) return;
    const action = JSON.stringify([name,plan.version,plan.workflow?.control_seq]);
    const key = keys.current[action] ||= crypto.randomUUID();
    setBusy(true); busyChanged?.(true); setError(""); setQuoteNotice("");
    try { await fn(key); delete keys.current[action]; changed(); }
    catch (e) {
      const message = errorMessage(e);
      const code = e instanceof ApiError ? e.code : message;
      if (deferredDraft && ["approveOnly","approve"].includes(name) &&
          ["REVIEW_CHANGED","VERSION_CONFLICT","SOURCE_BINDING_CHANGED"].includes(code)) {
        delete keys.current[action];
        setEntryReview(undefined);
        setReviewAttempt(n=>n+1);
        changed();
        setError("原审阅已失效，请核对最新条件后再次确认。");
        return;
      }
      setError(code.split("、").includes("DEVIATION_LIMIT") ? "报价已超出允许偏差。请先更新报价，再审阅并批准。" : message);
    }
    finally { setBusy(false); busyChanged?.(false); }
  }
  const { watch: w, broker_review: review } = plan;
  const presentation = planPresentation(plan, cached || !online ? undefined : account,businessNow());
  // The trigger moves when the full overview replaces the summary. Keep its dialogs mounted.
  const statusHelp = useStatusExplanation({plan, replay, cached: cached || !online});
  const { tone, group } = presentation;
  const remaining = useEntryRemaining(plan.spec.entry_deadline);
  const now = businessNow();
  const unapprovedRevision = plan.approved_version !== plan.version && (!plan.workflow || !!plan.workflow.candidate_version) && plan.state !== "archived";
  const freshDraft = isUnapprovedDraft(plan);
  const marketDraft = isMarketEntryDraft(plan);
  const deferredDraft = isDeferredEntryDraft(plan);
  const progress=plan.entry_progress??plan.workflow?.touch_progress;
  const watchEntry=!!(plan.watch_protection && plan.spec.entry_policy && !progress?.triggered &&
    !review?.orders.some(o=>o.status==="position"));
  const needsTouch=account.touch_entry_v1===true && !plan.approved_version && plan.spec.steps[0]?.intent.action==="open" && !plan.spec.entry_policy;
  const blockedPolicy=needsTouch || (plan.spec.entry_policy?.mode==="touch_v1"&&!account.touch_entry_v1);
  const deferredStart = !!plan.entry_preparation && !plan.commands.some(c =>
    c.version == null || c.version === plan.approved_version || plan.workflow?.in_flight.includes(c.id));
  const deferredArchive = !!plan.entry_preparation && !plan.commands.length && !plan.managed_positions?.length;
  const deadline = draftDeadline(plan);
  const draftExpired = unapprovedRevision && deadline <= now;
  const expiredDraft = freshDraft && draftExpired;
  const archiveExpired = !["unknown", "waiting"].includes(tone) && canArchiveExpiredPlan(plan, now);
  const renewal = plan.workflow?.phase==="renewal" && plan.state==="expired";
  const outstanding = !!(plan.workflow && (plan.workflow.positions || plan.workflow.pending || plan.workflow.in_flight.length));
  const archiveAction = !outstanding && (freshDraft || archiveExpired || ["stopped", "completed", "expired", "transferred", "released"].includes(plan.state) ||
    (deferredArchive && (["approved", "stopped", "expired"].includes(plan.state) || w?.status === "needs_review")));
  const unbound = isUnboundManagement(plan);
  const editorDraft = plan.state==="draft" && !plan.approved_version && !!plan.spec.entry_draft_v1;
  const waitingForApproval = !editorDraft && unapprovedRevision && !draftExpired && !unbound;
  const hasApprovedRevision = unapprovedRevision && plan.approved_version != null;
  const stopped = plan.state === "stopped";
  const paused = plan.state === "paused_entries";
  const interrupted = plan.conditions?.some(c=>c.evidence.exit_triggered && c.evidence.targets?.length);
  const terminal = plan.workflow?.group === "ended" || ["completed", "expired", "expiring", "transferred", "released"].includes(plan.state);
  const approvedExpired = !!plan.approved_spec &&
    ((deferredStart ? plan.approved_spec.entry_deadline ?? plan.approved_spec.expires_at : plan.approved_spec.expires_at) ?? Infinity) <= now;
  const guidance = plan.workflow?.actions;
  const permits = (action:string) => !guidance || guidance.some(item=>item.action===action && item.available);
  const activationBlocked = !permits(paused || stopped ? "resume" : "activate");
  const canActivate = plan.workflow?.phase !== "reapproval" && plan.workflow?.phase !== "rejected" && !unapprovedRevision && !plan.workflow?.entry_cancelled && !!plan.approved_version && !approvedExpired && !terminal && !interrupted && plan.state !== "active";
  const step = (plan.approved_spec ?? plan.spec).steps.find(s => s.intent.action === "open");
  const side = step?.intent.order_type?.split("_")[0];
  const context = [accountLabel, side === "buy" ? "做多" : side === "sell" ? "做空" : undefined, step?.condition?.capture?.timeframe ?? step?.condition?.signal?.timeframe].filter(Boolean).join(" · ");
  const label = presentation.label;
  const reason = reasons[w?.waiting_for || w?.reason || ""];
  const next = presentation.detail === plan.spec.title ? undefined : presentation.detail;
  const approvedNext = hasApprovedRevision && plan.state === "active" && (plan.supervision?.next_action || w?.next);
  const protectionNote = w?.protection_status === "sent" ? "等待券商确认" : w?.protection_status === "done" ? "已确认" :
    w?.protection_status === "no_improvement" ? "保留原止损" : w?.protection_status === "failed" ? "待核对" : undefined;
  const showWatchPrices = !!w && group !== "ended" && !!plan.approved_version &&
    ((!w.filled && (w.entry || w.initial_sl)) || (w.current_sl && !review?.orders.length) || w.protection_sl || protectionNote);
  const batch = !!(Object.keys(plan.spec.positions??{}).length || Object.keys(plan.spec.external??{}).length);
  const initial = !batch && !plan.approved_version && plan.spec.schema_version===2 && !deferredDraft;
  const reviewing = waitingForApproval && (hasApprovedRevision || batch) && plan.spec.schema_version === 2;
  const editable = !unapprovedRevision && !plan.spec.split_entry && !step?.condition?.capture && !!step && !!plan.approved_version &&
    ["active", "paused_entries", "approved", "expired"].includes(plan.state) &&
    review?.orders.filter(o => o.status === "position").length === 1;
  const reviewKey = JSON.stringify([accountId, plan.id, plan.version, plan.digest]);
  const [entryReview,setEntryReview] = useState<{key:string; message:string; valid:boolean;activation?:import("./trading").Activation;queue?:ExitQueue}>();
  const [reviewAttempt, setReviewAttempt] = useState(0);
  const currentReview = entryReview?.key === reviewKey ? entryReview : undefined;
  useEffect(() => {
    setEntryReview(undefined);
    if (!waitingForApproval || !online || (!deferredDraft && !(initial && plan.spec.steps.some(s=>s.exit_window_seconds)))) return;
    let active = true;
    void (deferredDraft ? trading.previewEntry(accountId,plan.id) : trading.review(accountId,plan.id).then(r=>({...r,plan_id:plan.id,steps:undefined}))).then(preview => {
      if (!active) return;
      if (preview.plan_id !== plan.id || preview.version !== plan.version || preview.digest !== plan.digest)
        throw new Error("计划版本已变化，请刷新后重新审阅");
      const message = !deferredDraft ? "" : preview.issues.length ? preview.steps?.find(s=>s.error)?.error?.message || preview.issues.join("、") :
        entryEstimate(preview,plan.spec.entry_policy?.parts);
      setEntryReview({key:reviewKey,message,activation:"activation" in preview?preview.activation:undefined,queue:preview.exit_queue,valid:!preview.issues.length});
    }).catch(error => {
      if (active) setEntryReview({key:reviewKey,message:errorMessage(error),valid:false});
    });
    return () => {active=false;};
  },[accountId,plan.id,plan.version,plan.digest,reviewKey,deferredDraft,initial,waitingForApproval,online,reviewAttempt]);
  const amendmentKey = JSON.stringify([accountId, plan.id]);
  const [restoredAttempt, setRestoredAttempt] = useState<PendingAmendment>();
  useEffect(() => {
    let active = true;
    void session.recoverAmendment(amendmentKey).then(attempt => {
      if (active) setRestoredAttempt(attempt);
    }).catch(() => {});
    return () => {active = false;};
  }, [session, amendmentKey]);
  const pendingAmendment = session.pendingAmendments.get(amendmentKey) ?? restoredAttempt;
  if (page === "edit" && plan.state === "archived") return <p role="status">此计划只可查看。</p>;
  if (page === "release" && release) return <div className="mobile-trading plan-amend holding-handoff">
    <header>{accountIdentity}<p>{plan.spec.title} · 解除托管 {release.items.length} 笔</p></header>
    <p>停止下列自动动作。持仓继续保留，现有券商止损和止盈不变。之后可重新选择管理计划。</p>
    {release.items.map(o=><section className="handoff-review-item" key={o.position_id}>
      <strong>{o.symbol} · #{o.ticket} · {price(o.lots)} 手</strong>
      <p>SL {price(o.sl)} · TP {Number(o.tp)?price(o.tp):"未设"}</p>
      {o.rules.map(r=><p key={r.step_id}>停止{r.module==="protection"?"保护":"退出"} · {r.side} {r.comparison} {price(r.level)}</p>)}
    </section>)}
    {error && <p role="alert">{error}</p>}
    {footer && createPortal(<footer className="mobile-sheet-actions trading-actions oms-actions">
      <Button variant="outline" disabled={busy} onClick={()=>{setRelease(undefined);setError("");back();}}>返回详情</Button>
      <Button disabled={busy||disabled||plan.digest!==release.digest||plan.version!==release.version} onClick={()=>void act("release",async key=>{
        await trading.release(accountId,plan,release.review_digest,key);setRelease(undefined);back();
      })}>确认解除托管</Button>
    </footer>, footer)}
  </div>;
  if (page === "edit") return <PlanAdjustment account={account} continuousAvailable={(demo || !!plan.approved_spec?.entry_policy) && account.until_flat_available===true} focusModule={params.get("module")} footer={footer} summary={spec => <PlanSummary spec={spec} showTitle={false}/>}
    plan={plan} accountId={accountId} accountIdentity={accountIdentity} attempt={pendingAmendment}
    ruleContext={review?.orders[0] && {accountId,online,tick:instruments?.find(i=>i.symbol===review.orders[0].symbol)?.tick_size,symbol:review.orders[0].symbol,side:review.orders[0].order_type,
      source:exitSources?.[review.orders[0].symbol],currency,demo,
      guardFrame:step?.condition?.capture?.timeframe??step?.condition?.signal?.timeframe??"H4",
      inheritedGuard:plan.managed_positions?.find(p=>p.ticket===review.orders[0].ticket)?.original_fill_guard?.timeframe,
      targets:[{value:review.orders[0].ticket,label:`#${review.orders[0].ticket}`}]}}
    remember={async attempt => {
      if (!attempt) setRestoredAttempt(undefined);
      await session.rememberAmendment(amendmentKey, attempt);
    }}
    disabled={disabled} busyChanged={busyChanged} dirtyChanged={dirtyChanged} saved={updated}
    done={result => { dirtyChanged?.(false); if (result) updated(result); back(); }} />;
  const filledEntry=singleEntryReceipt(plan);
  const revisionNotice = hasApprovedRevision && plan.approved_spec && versionNote(plan);
  const overview = (presentation.single || (!!plan.rules?.length && ((group==="watch" && tone==="protect") ||
    (paused && tone==="paused")))) && !unapprovedRevision &&
    review?.complete && review.orders.length>0 && review.orders.every(o=>o.status==="position") && !interrupted;
  const positions = review?.orders.filter(order => order.status === "position") ?? [];
  const hasValidationOrders = positions.length > 0 || Number(progress?.pending) > 0 ||
    Number(plan.workflow?.pending) > 0 || Number(plan.workflow?.positions) > 0 ||
    !!review?.orders.some(order => order.status === "pending");
  const held=account.watch_v1 && group==="watch" && !terminal && (!unapprovedRevision || !!revisionNotice) && !interrupted &&
    !plan.workflow?.position_conflict && !!plan.workflow?.watch_orders?.length && review?.complete &&
    positions.length===review.orders.length && positions.length===plan.workflow.watch_orders.length &&
    positions.every(o=>plan.workflow!.watch_orders!.some(t=>t.ticket===o.ticket&&t.status==="position"));
  const canTransfer = !!(manage && !terminal && plan.state !== "archived" && !unapprovedRevision);
  if(page === "positions")return <div className="mobile-trading plan-sheet">
    {positions.length > 0 ?
      <PlanHoldings cached={cached} plan={plan} currency={currency} orders={positions} sourceNames={sourceNames}
      expansion={holdingExpansion} entryKey={holdingKey}
      disabled={disabled||busy} openOrder={openOrder} openPlan={openPlan}
      transfer={canTransfer?(ticket)=>manage!(ticket ? "transfer" : "join",ticket):undefined}/>
    : <p role="status" className="plan-sheet-muted">当前没有可核实的托管持仓，请返回计划详情查看状态。</p>}
  </div>;

  if (page === "versions") return <PlanVersions key={plan.id+":"+plan.version}
    plan={plan} waiting={waitingForApproval} expired={draftExpired} unbound={unbound}
    eventDetail={id=>navigate("event", new URLSearchParams({id}))}
    summary={spec=><PlanSummary spec={spec} showTitle={false}/>}
    templates={!unbound && <TradingDisclosure title="规则模板" meta={plan.spec.template_source ? "源版本 v"+plan.spec.template_source.version : undefined}>
      <PlanTemplates accountId={accountId} plan={plan} disabled={disabled||busy}/>
    </TradingDisclosure>}/>;

  if (page === "rule") return <PlanRuleDetail plan={plan} params={params} navigate={navigate} footer={footer} openOrder={openOrder} openPlan={openPlan} batch={batch} disabled={disabled || busy || terminal || unapprovedRevision} />;
  if (page === "event") return <PlanEventDetail plan={plan} params={params} openPlan={openPlan} />;
  if (page === "rules") return <div className="mobile-trading plan-sheet">
    {overview ? <PlanOverview cached={cached} plan={plan} currency={currency} navigate={navigate} disabled={true} rulesOnly />
      : <><section className="plan-detail-card"><PlanSummary spec={plan.approved_spec ?? plan.spec} showTitle={false} /></section>
          {!!plan.rules?.length && <PlanRuleDetail plan={plan} params={new URLSearchParams()} navigate={navigate} />}</>}
  </div>;

  if(page === "timeline")return <div className="mobile-trading plan-sheet plan-sheet-subpage plan-process">
    {!!positions.length && <>
      <PlanHoldings cached={cached} plan={plan} currency={currency} orders={positions} sourceNames={sourceNames} timeline openHoldings={() => navigate("positions")}
        disabled={disabled||busy} openOrder={openOrder} openPlan={openPlan}/>
    </>}
    <PlanWatchTimeline plan={plan} openEvent={id => navigate("event", new URLSearchParams({id}))}
      openRule={query => navigate("rule", query)} openRules={() => navigate("rules")} />
    <div className="oms-overview plan-process-links">
      <PortionList plan={plan} navigate={navigate}/>
      {plan.rules?.map(rule=>{
        if(!rule.portion || rule.state!=="interrupted")return null;
        const pending=rule.targets?.filter(t=>!t.confirmed);
        const target=pending?.length===1?pending[0]:undefined;
        if(!target || !["expired","rejected","unsent"].includes(target.state??""))return null;
        const id=target.command_id??"unsent";
        return <section key={id} className="group">
          <Button variant="outline" disabled={disabled||busy} onClick={()=>void act("review-"+id,async()=>{
            setRetry(await trading.reviewPortion(accountId,plan,rule.step_id,id));
          })}>仅处理 #{target.ticket} · {target.close_lots} 手</Button>
          {retry?.command_id===id && retry.step_id===rule.step_id && retry.version===plan.version && <>
            <p>第 {retry.number} 份 · {displayTime(retry.trigger.observed_at,true)} 触发 · {retry.reason}</p>
            <p>当前价 {retry.price} · 最大点差 {retry.max_spread} · 允许偏离 {retry.max_deviation}</p>
            <p>派发截止 {displayTime(retry.deadline,true)}</p>
            <Button disabled={disabled||busy||businessNow()>=retry.deadline} onClick={()=>void act("retry-"+retry.digest,async key=>{
              await trading.retryPortion(accountId,retry,key);setRetry(undefined);
            })}>批准市价平仓 {retry.lots} 手</Button>
          </>}
          {manage && <Button variant="ghost" disabled={disabled||busy} onClick={()=>manage("edit")}>按余仓重分</Button>}
        </section>;
      })}
      <section className="group">
        <button className="row" onClick={() => navigate("rules")}><ListChecks size={19}/><span><b>全部计划规则</b></span><small>按持仓查看</small><ChevronRight size={16}/></button>
      </section>
      <section className="group">
        <button className="row" onClick={() => navigate("versions")}><BookOpen size={19}/><span><b>交易思路与版本</b></span><small>v{plan.version}</small><ChevronRight size={16}/></button>
      </section>
    </div>
  </div>;

  if (page === "release") return <div className="plan-detail-card"><p>请重新取得解除托管的审阅结果。</p>
    <Button variant="outline" onClick={back}>返回计划管理</Button></div>;
  const canRelease = (manage || plan.spec.attached) && !unapprovedRevision &&
    !["released", "completed", "transferred", "expiring"].includes(plan.state);
  const canPause = !terminal && !approvedExpired && !filledEntry && !plan.spec.attached && !paused && !stopped;
  const canResume = (paused || stopped) && canActivate && !filledEntry;
  const canStop = !terminal && !stopped;
  const actions=plan.workflow?.controls_enabled ? plan.workflow:undefined;
  const scaleRules=plan.approved_spec?.steps.filter(s=>s.condition?.scale) ?? [];
  const changeControl=(name:string,rule?:string)=>void act(rule?name+"/"+rule:name,async key=>{
    updated(await trading.workflowControl(accountId,plan,name,key,rule));
  },true);
  const gap = plan.workflow?.watch_gap;
  const showHistory=!!((account.watch_v1&&group==="ended"&&presentation.key==="closed"&&!outstanding&&!review?.orders.length)||replay || plan.state==="archived" || (plan.state==="completed" && tone==="ended" && review?.complete && !review.orders.length));
  const closedCard=account.watch_v1&&!freshDraft&&!deferredArchive&&showHistory&&group==="ended"&&presentation.key==="closed"&&!!plan.approved_version&&
    plan.state!=="archived"&&!outstanding&&!review?.orders.length;
  const pendingCard=account.watch_v1&&group==="watch"&&!held&&!showHistory&&(!unapprovedRevision||!!revisionNotice)&&
    !terminal&&!plan.workflow?.position_conflict&&review?.complete&&review.orders.some(o=>o.status==="pending")&&
    review.orders.length===plan.workflow?.watch_orders?.length&&review.orders.every(o=>plan.workflow!.watch_orders!.some(t=>t.ticket===o.ticket&&t.status===o.status));
  const showEntry=!filledEntry && !terminal && !unapprovedRevision && step?.module==="entry" && plan.approved_spec && !positions.length && !stopped;
  const ticketSummary=<><WatchCard account={account} plan={plan} detail stale={!!cached||!online}/>
    <small className="watch-notice">{virtual?"模拟通知 · 不外发":"外部通知 · "+notificationStatus(account)}</small></>;
  const actionFooter=editorDraft||renewal||unbound||pendingAmendment||waitingForApproval||(canActivate&&!filledEntry)||archiveAction||error||quoteNotice;
  const statusLine=<div className="oms-current-status">
    {statusHelp.trigger}
    {presentation.market && <small>{presentation.market}</small>}
    {presentation.note && <small>{presentation.note}</small>}
    {presentation.key==="transferred" && plan.workflow?.transfer_targets?.map((id,i)=>
      <Button key={id} variant="plain" onClick={()=>openPlan(id)}>查看接收计划{(plan.workflow?.transfer_targets?.length??0)>1?" "+(i+1):""}</Button>)}
  </div>;
  const showOrders=()=>{const list=brokerList.current;if(list){list.open=true;list.scrollIntoView({block:"start"});}else navigate("timeline");};
  const nextCard={account,plan,cached:!!cached||!online,navigate,status:statusLine,showOrders};
  const entryCard=account.watch_v1&&group==="watch"&&showEntry&&!plan.workflow?.position_conflict&&
    (pendingCard||(!review?.orders.length&&!plan.workflow?.watch_orders?.length&&plan.spec.entry_policy?.mode==="touch_v1"));
  const checkCard=account.watch_v1&&group==="attention"&&plan.approved_version&&!showHistory&&!unbound&&plan.workflow?.group==="processing";
  const gapReview=gap && plan.workflow?.phase==="gap_review" && <>
    <p>请核对 {displayTime(gap.since)} 起{gap.recovered_at && "至 "+displayTime(gap.recovered_at)} 的行情和交易记录，确认有无漏执行。核对不会补单或改变持仓。</p>
    <Button variant="outline" onClick={openLogs}>查看交易日志</Button>
    {actions?.phase==="gap_review" && gap.recovered_at && <Button disabled={draftDisabled||busy}
      onClick={()=>changeControl("review_gap")}>已核对中断记录</Button>}
  </>;
  const statusBody=<>
        {gapReview}
        {tone === "unknown" ? <>
          <p role="alert">先在 MT4 核对当前订单和历史。确认前请勿重复提交。</p>
          {plan.supervision?.command_id || plan.commands.some(command => command.state === "unknown") ?
            <Button variant="outline" onClick={() => navigate("event", new URLSearchParams({command: plan.supervision?.command_id ??
              plan.commands.find(command => command.state === "unknown")!.id}))}>核对原指令</Button> :
            <Button variant="outline" onClick={openLogs}>打开交易日志</Button>}
        </> : expiredDraft ? <p>{displayTime(deadline)} 已过期。草稿未获批准，也未发送交易指令。</p> :
          archiveExpired && !plan.workflow?.outcome_code ? <p>{displayTime(plan.approved_spec?.expires_at)} 已到期。{plan.commands.some(c => c.payload.action === "open" && c.state === "rejected") && "券商拒绝了入场。"}无关联持仓、挂单或未决回执。</p> :
          plan.workflow?.quality && group!=="ended" && tone!=="review" ? <p>{next}</p> :
          gapReview ? null : tone === "review" || tone === "blocked" ? <p role="alert">{tone === "review" && reason ? reason : next}</p> :
          paused ? <p>暂停新增入场。已有持仓的管理规则继续有效。</p> :
          stopped ? <p>OMS 已停止动态管理。券商已有订单和止损止盈继续有效。</p> :
          (group === "watch" || presentation.key==="managed") && next ? <p className="plan-next"><span className="plan-sheet-muted">下一步</span>{" "}
            <span>{next.split(" · ").map((part,index)=>
              <span className="next-clause" key={index}>{index>0 && " · "}{part}</span>)}</span>
            {presentation.at != null && <time>预计 {displayTime(presentation.at, true)}</time>}</p> : null}
        {hasApprovedRevision && <p className="plan-sheet-muted">v{plan.version} {draftExpired ? "草稿已过期" : "待批准"} · 当前批准版本 v{plan.approved_version}
          {tone === "draft" && approvedNext && <><br />当前版本下一步 · {approvedNext}</>}</p>}
      </>;
  const statusCard=<div className="hero plan-sheet-status" data-tone={tone}>
    <div className="plan-sheet-meta"><span>{context}</span><span>v{plan.version}</span></div>
    {statusLine}{statusBody}
  </div>;
  return <div className="mobile-trading plan-sheet">
    <MobileSheet open={page === "manage"} title="计划管理" description={accountLabel + " · v" + plan.version}
      className="plan-management-menu" close={back} dismissible={!busy}>
      <div className="plan-management-groups">
        {closedCard?<section>
          {archiveAction&&<>
            <ManagementRow icon={Archive} title="核对后归档" disabled={((freshDraft||deferredArchive)?draftDisabled:disabled)||busy}
              onClick={()=>void act("archive",key=>trading.control(accountId,plan,"archive",key),freshDraft||deferredArchive)}/>
            <ManagementRow icon={TriangleAlert} danger title="作废并归档" disabled={((freshDraft||deferredArchive)?draftDisabled:disabled)||busy}
              onClick={()=>setVoidConfirm(true)}/>
          </>}
        </section>:<section>
          <ManagementRow icon={Layers} title="管理持仓" disabled={busy} onClick={() => navigate("positions")}/>
          {(plan.spec.entry_policy || hasValidationOrders)&&<PlanValidation account={account} plan={plan} current={!!plan.approved_version && hasValidationOrders}/>}
          <ManagementRow icon={Pencil} title="调整计划" hint={watchEntry && Number(progress?.pending)>0 ?
            "可先编辑。重新批准前须暂停新增并核实全部撤单，原票仍可能成交" : undefined} disabled={disabled || busy} onClick={() => watchEntry || editorDraft || (actions && !actions.positions && plan.entry_preparation && restoreEntry(plan) && !terminal) ? editDraft(plan) : navigate("edit")}/>
          {canTransfer && !stopped && positions.length > 0 &&
            <ManagementRow icon={ArrowRightLeft} title="转交管理" disabled={disabled || busy} onClick={() => manage!("transfer")}/>}
        </section>}
        {plan.state !== "archived" && !!plan.approved_version && <>
          {actions && <section>
            {hasApprovedRevision && <ManagementRow icon={Unlink} title="撤回本次修改" hint="保留原批准版本" disabled={!permits("withdraw")||draftDisabled||busy} onClick={()=>changeControl("withdraw")}/>}
            {!terminal && (!actions.positions || Number(progress?.pending)>0) && plan.entry_preparation && !actions.entry_cancelled && !stopped &&
              <ManagementRow icon={TriangleAlert} danger title={progress?.triggered?"撤销剩余挂单":"取消本次入场"} hint="按授权撤单，已成交持仓继续管理" disabled={!permits("cancel_entry")||draftDisabled||busy} onClick={()=>changeControl("cancel_entry")}/>}
            {plan.approved_spec?.steps.some(s=>s.condition?.scale) && !terminal && !stopped && actions.add_control!=="stop_add" && <>
              {!actions.add_control && scaleRules.map((step,index)=>{
                const id=step.rule_id;
                const status=id && actions.add_rules?.[id];
                if(!id || (scaleRules.length===1 && !status))return null;
                const action=status?"resume_add":"pause_add";
                return <div key={id}>
                  <ManagementRow icon={status?Play:Pause} title={`加仓 ${index+1} · ${status==="stop_add"?"已停止":status?"恢复":"暂停"}`}
                    hint={step.id} disabled={status==="stop_add"||busy||draftDisabled||!permits(action)|| (!!status&&(disabled||paused))}
                    onClick={()=>changeControl(action,id)}/>
                  {status!=="stop_add"&&<ManagementRow icon={TriangleAlert} danger title={`停止加仓 ${index+1}`} disabled={busy||draftDisabled||!permits("stop_add")} onClick={()=>changeControl("stop_add",id)}/>}
                </div>;
              })}
              <ManagementRow icon={actions.add_control?Play:Pause} title={actions.add_control?"恢复加仓":"暂停加仓"}
                disabled={busy || draftDisabled || !permits(actions.add_control?"resume_add":"pause_add") || (!!actions.add_control && (disabled || paused))}
                onClick={()=>changeControl(actions.add_control?"resume_add":"pause_add")}/>
              <ManagementRow icon={TriangleAlert} title="停止剩余加仓" hint="保留持仓保护与平仓规则" danger disabled={draftDisabled||busy} onClick={()=>changeControl("stop_add")}/>
            </>}
          </section>}
          {(canPause || canResume || canStop) && <section>
            {canPause && <ManagementRow icon={Pause} title={actions?"暂停新增风险":"暂停新增入场"} hint={watchEntry?"将逐票撤销首仓挂单。已成交持仓继续管理":"保留保护与平仓"} disabled={(actions?draftDisabled:disabled) || busy}
              onClick={() => actions ? changeControl("pause_risk") : void act("pause", key => trading.control(accountId, plan, "pause_entries", key))}/>}
            {canResume && <ManagementRow icon={Play} title={stopped ? "恢复动态管理" : "恢复新增入场"}
              disabled={activationBlocked || (deferredStart ? draftDisabled : disabled) || busy}
              onClick={() => void act("activate", async key => {
                updated(await trading.control(accountId, plan, "activate", key));
              }, deferredStart)}/>}
            {canStop && <ManagementRow icon={TriangleAlert} title="停止动态管理" danger disabled={disabled || busy}
              onClick={() => void act("stop", key => trading.control(accountId, plan, "stop_management", key))}/>}
          </section>}
          {(canRelease || !archiveAction) && <section>
            {canRelease && <ManagementRow icon={Unlink} title="解除托管" disabled={disabled || busy}
              onClick={() => void act("releasePreview", async () => {
                const check = await trading.reviewRelease(accountId, plan.id);
                if (check.version !== plan.version || check.digest !== plan.digest) throw new Error("版本已更新，请重新打开详情");
                setRelease(check);
                navigate("release");
              })}/>}
            {!archiveAction && <ManagementRow icon={Archive} title="核对后归档" disabled={disabled || busy}
              onClick={() => void act("archive", key => trading.control(accountId, plan, "archive", key))}/>}
          </section>}
        </>}
        {error && <p role="alert">{error}</p>}
      </div>
    </MobileSheet>
    {statusHelp.overlays}
    {revisionNotice && !showHistory && <div className="plan-revision-note" role="status">{revisionNotice}</div>}
    {closedCard?<section className="watch-pending">
      <div className="watch-heading"><b>● 核对结果</b>{statusLine}</div>
      <div className="watch-focus"><strong>已结束</strong><span>{presentation.detail}</span></div>
      <span>{cached||!online||!review?.complete?"当前快照待核实":"余仓 0 手 · 余单 0 票"}</span>
    </section>:((overview&&!held) || showHistory) && !checkCard && statusLine}
    {overview && !checkCard && !showHistory && gapReview}
    {pendingCard&&!showEntry&&<div className="oms-overview">
      <PlanNextCard {...nextCard}/>
      <small className="watch-notice">{virtual?"模拟通知 · 不外发":"外部通知 · "+notificationStatus(account)}</small>
    </div>}
    {account.watch_v1&&!showHistory&&!held&&!pendingCard&&!checkCard&&<><WatchCard account={account} plan={plan} detail stale={!!cached||!online}/><small>{virtual?"模拟通知 · 不外发":"外部通知 · "+notificationStatus(account)}</small></>}
    {showHistory&&<PlanValidation account={account} plan={plan}/>}
    {showHistory ?
      <section ref={historyPanel} aria-label="计划状态">{plan.state==="archived" && <small className="plan-sheet-muted">已归档</small>}<CompletedPlan key={accountId+":"+plan.id} accountId={accountId} planId={plan.id}
        status={(replay && historyLabel(replay)) || label}
        currency={currency} online={online} initial={replay} openPlan={openPlan}/></section> :
    held||overview ? <PlanOverview cached={cached} plan={plan} currency={currency} navigate={navigate}
      watchHero={held||checkCard?<><PlanNextCard {...nextCard} notice={checkCard?statusBody:undefined}/><small className="watch-notice">{virtual?"模拟通知 · 不外发":"外部通知 · "+notificationStatus(account)}</small></>:undefined}
      onAdd={presentation.single && editable ? ()=>navigate("edit") : undefined} disabled={disabled||busy}/> :
    checkCard&&!showEntry?<div className="oms-overview"><PlanNextCard {...nextCard} notice={statusBody}/></div>:
    showEntry ?
      <div ref={entryPanel}><EntryWatch plan={plan} account={account} step={step} live={online&&!cached&&!plan.workflow?.reconnecting&&plan.workflow?.freshness!=="stale"} pending={!!review?.orders.length}
        nextCard={checkCard?{...nextCard,notice:statusBody}:entryCard?nextCard:undefined} ticketSummary={pendingCard?ticketSummary:undefined}
        header={checkCard||entryCard&&!pendingCard?null:pendingCard?<><strong className="focusTitle">{progress?.triggered?"等待余单核对":step.intent.order_type==="sell_stop"?"等待触价卖出":step.intent.order_type==="buy_stop"?"等待触价买入":label}</strong></>:statusCard} summary={spec=><PlanSummary spec={spec} showTitle={false}/>}/></div> :
    pendingCard?null:
    <section className="oms-overview" aria-label="计划状态">{statusCard}</section>}

    {pendingCard&&positions.length>0&&<div className="oms-overview">
      <section className="group">
        <button className="row" onClick={()=>navigate("rules")}><ListChecks size={19}/><span><b>计划规则</b></span><small>逐票查看</small><ChevronRight size={16}/></button>
      </section>
    </div>}
    {plan.workflow?.minute_backlog && <p className="plan-supplement">{minuteWarning(plan.workflow)}</p>}
    {plan.watch_scope&&<details><summary>已成交持仓保护 v{plan.watch_scope.version} · 余单沿用 v{plan.approved_version}</summary>
      <p>{plan.managed_positions?.filter(p=>Object.values(plan.watch_scope!.spec.positions??{}).includes(p.position_id)).map(p=>"#"+p.ticket).join("、")}</p>
      <PlanSummary spec={plan.watch_scope.spec} showTitle={false}/></details>}
    {progress&&!(account.watch_v1&&showHistory)&&<OrderProgress progress={progress} offline={!!cached||!online||plan.workflow?.phase==="reconnecting"||plan.workflow?.freshness==="stale"}/>}
    <ScaleProgress plan={plan}/>
    {!terminal && (waitingForApproval ? plan.spec : plan.approved_spec)?.steps.filter(s=>s.condition?.scale).map(s=>{
      const current = waitingForApproval ? plan.spec : plan.approved_spec!;
      const alias = s.trigger ?? "";
      const id = current.positions?.[alias] ?? plan.conditions?.find(r=>r.step_id===s.id && r.version===plan.approved_version)?.evidence.reference;
      const ticket = plan.managed_positions?.find(pos=>pos.position_id===id)?.ticket ?? current.external?.[alias]?.ticket ?? current.attached?.ticket;
      return <ScaleReview tick={instruments?.find(i=>i.symbol===s.intent.symbol)?.tick_size} key={s.id} accountId={accountId} spec={current} step={s} ticket={ticket}/>;
    })}
    <ScaleSummary step={plan.spec.pending_scale}/>
    {!held && !overview && <AllocationSummary plan={plan}/>}
    {review && !unbound && <div className="trading-review plan-sheet-review">
      {Object.entries(review.quantity_difference).map(([ticket, lots]) => <p role="alert" key={ticket}>#{ticket} 数量待核对，差额 {lots} 手</p>)}
      {Object.keys(review.protection_conflicts).map(ticket => <p role="alert" key={ticket}>#{ticket} 保护与确认值不一致</p>)}
      {tone !== "unknown" && !!review.unresolved_commands.length && <p role="alert">待核对指令 {review.unresolved_commands.length} 条</p>}
      {!review.complete && <p role="alert">券商快照不完整</p>}
    </div>}
    {plan.conditions?.filter(c=>c.evidence.targets?.length).map(c=><section key={c.step_id}>
      <strong>{c.evidence.exit_triggered ? stopped ? "分笔退出中断 · 请重新审阅余仓" : "分笔退出中" : "分笔退出记录"}</strong>
      <ExitReceipts items={c.evidence.targets!}/>
    </section>)}
    {!!plan.split_entries?.length && <section className="plan-detail-card" aria-label="拆票执行">
      <h3>拆票执行</h3>
      <dl className="mobile-facts">{plan.split_entries.map((leg,index)=><div key={leg.step_id}>
        <dt>{index === 0 ? "券商止盈票" : "余量票"} · {price(leg.lots)} 手</dt>
        <dd>{splitPhases[leg.state] ?? leg.state}{leg.ticket && ` · #${leg.ticket}`}
          {leg.reason && <small>{splitReasons[leg.reason] ?? leg.reason}</small>}
        </dd>
      </div>)}</dl>
    </section>}
    {unbound && plan.spec.management_rules && <section className="plan-detail-card">
      <strong>{plan.spec.management_rules.symbol} · {plan.spec.management_rules.side === "buy" ? "多仓" : "空仓"}</strong>
      {plan.spec.management_rules.rules.map((rule,index) => <p key={index}>
        {rule.managed_exit?.protection ?
          [rule.managed_exit.candle?.timeframe, stopSummary(rule.managed_exit.protection)].filter(Boolean).join(" · ") : <>
        {rule.unit === "r" ? `盈利 ≥ ${rule.value}R` : `价格 ${rule.unit === "above" ? "≥" : "≤"} ${rule.value}`}
        {" · "}{rule.action === "be" ? "移至保本" : rule.action === "stop" ? "收紧至 " + rule.stop :
          rule.action === "all" ? "平全部余仓" : "平原仓 " + rule.percent + "%"}</>}
      </p>)}
    </section>}
    {waitingForApproval && <ManualReview review={impact} checked={checked} acknowledge={v=>setAccepted(v?impact?.impact_digest:undefined)}
        locked={busy}/>}
    {waitingForApproval && !(held && revisionNotice) && <section className="plan-detail-card" aria-label="待批准规则">
      {plan.entry_summary && <p>{plan.entry_summary.text}</p>}
      {deferredDraft && <p role="status">{currentReview ? currentReview.message : "正在核对入场条件…"}</p>}
      <ExitQueueReview queue={currentReview?.queue}/>
      {initial || deferredDraft || plan.spec.split_entry?<PlanSummary spec={plan.spec} remaining={remaining} showTitle={false}/>:<PlanReviewFacts spec={plan.spec} />}
    </section>}
    {pendingCard&&review?<details ref={brokerList} className="watch-pending"><summary>逐票核对 · {review.orders.length} 笔</summary>
      <PlanBrokerOrders review={review} openOrder={openOrder}/></details>:
      !held && !overview && review && !!review.orders.length && <PlanBrokerOrders review={review} openOrder={openOrder} />}
    {showWatchPrices && <dl className="plan-sheet-facts">
      {!w.filled && w.entry && <div><dt>计划参考入场</dt><dd>{price(w.entry)}{w.lots && ` · ${price(w.lots)} 手`}</dd></div>}
      {!w.filled && w.candidate_sl && w.candidate_at && <div><dt>最近计算止损</dt><dd>{price(w.candidate_sl)} · {displayTime(w.candidate_at,true)}</dd></div>}
      {!w.filled && w.initial_sl && <div><dt>{step?.initial_stop_v1&&w.status==="pending_entry"?"挂单回执止损":"计划初始止损"}</dt><dd>{price(w.initial_sl)}</dd></div>}
      {w.current_sl && !review?.orders.length && <div><dt>计划记录止损</dt><dd>{price(w.current_sl)}</dd></div>}
      {(w.protection_sl || protectionNote) && <div><dt>{w.protection_sl ? "保护参考价" : "保护止损"}</dt>
        <dd>{w.protection_sl && price(w.protection_sl)}{protectionNote && <small>{protectionNote}</small>}</dd></div>}
    </dl>}
    {review && !review.orders.length && review.complete && !waitingForApproval && step?.module!=="entry" && group === "watch" &&
      <p className="plan-sheet-muted plan-sheet-empty">最近券商快照中没有可确认的关联持仓或挂单。</p>}

    {!held && !overview && <div className="oms-overview">
      <PlanDetailLinks version={plan.version} navigate={navigate}/>
    </div>}
    {closedCard&&error&&<p role="alert">{error}</p>}
    {closedCard && footer && createPortal(<div className="mobile-sheet-actions trading-actions oms-actions">
      <Button variant="outline" onClick={()=>{
        const panel=historyPanel.current;
        const order=panel?.querySelector<HTMLButtonElement>(".plan-history-order");
        (order??panel)?.scrollIntoView({block:"center"});
        order?.focus({preventScroll:true});
      }}>查看订单</Button>
      <Button onClick={back}>返回列表</Button>
    </div>,footer)}
    {pendingCard && footer && !actionFooter && createPortal(
      <div className="mobile-sheet-actions trading-actions oms-actions">
        {positions.length>0&&<Button variant="outline" onClick={()=>navigate("positions")}>查看持仓 · {positions.length}</Button>}
        <Button onClick={showOrders}>查看挂单</Button>
        {showEntry&&step?.condition?.signal?.basis==="trend"&&<Button variant="outline" onClick={()=>{
          const chart=entryPanel.current?.querySelector<HTMLButtonElement>(".entry-chart");
          if(chart&&!chart.disabled)chart.click();else navigate("rules");
        }}>查看趋势线</Button>}
      </div>,footer)}
    {held && footer && !actionFooter && !unapprovedRevision && createPortal(
      <div className="mobile-sheet-actions trading-actions oms-actions">
        <Button variant="outline" onClick={()=>navigate("positions")}>查看持仓 · {positions.length}</Button>
        <Button disabled={disabled||busy} onClick={()=>navigate("edit")}>调整计划</Button>
      </div>,footer)}
    {!closedCard && plan.state !== "archived" && actionFooter && footer && createPortal(
    <div className="trading-actions mobile-sheet-actions plan-actions oms-actions" data-market-draft={marketDraft && !draftExpired}>
      {renewal && !pendingAmendment && !waitingForApproval && <Button disabled={disabled || busy || cached}
        onClick={()=>navigate("edit",new URLSearchParams({renew:"1"}))}>继续管理</Button>}
      {unbound && manage && <Button disabled={disabled || busy} onClick={() => manage("join")}>加入持仓</Button>}
      {(editorDraft || unbound || (deferredDraft && restoreEntry(plan))) && <Button variant="outline" disabled={draftDisabled || busy} onClick={() => editDraft(plan)}>编辑草稿</Button>}
      {error && <p role="alert" className="mobile-inline-error">{error}</p>}
      {quoteNotice && <p role="status" className="plan-sheet-muted draft-quote-notice">{quoteNotice}</p>}
      {(reviewing || pendingAmendment) && <Button disabled={disabled || busy}
        onClick={() => watchEntry ? editDraft(plan) : batch && !plan.watch_protection ? manage?.("review") : navigate("edit")}>
        {pendingAmendment ? "核对批准结果" : "审阅修改"}
      </Button>}
      {waitingForApproval && plan.spec.split_entry && <p>拆票入场已关闭，请归档后另建单票计划。</p>}
      {waitingForApproval&&blockedPolicy&&<p role="alert">{needsTouch?"旧版入场须明确改为长期触价挂单后重新审阅":"当前账户未开放触价计划"}</p>}
      {!virtual && waitingForApproval && !blockedPolicy && deferredDraft && currentReview?.activation?.enabled && !reviewing &&
        <Button variant="outline" disabled={draftDisabled||busy||!currentReview.valid}
          onClick={()=>void act("approveOnly",async key=>updated(await trading.approveEntry(accountId,plan,key,account.watch_v1?currentReview?.activation:undefined)),true)}>仅批准</Button>}
      {waitingForApproval && !blockedPolicy && !plan.spec.split_entry && !reviewing && <Button disabled={(deferredDraft ? draftDisabled || !currentReview?.valid : disabled) || busy || (!deferredDraft && needsCheck)} onClick={() => void act("approve", async key => {
        if (deferredDraft) {
          updated(currentReview?.activation?.enabled
            ? await session.approveAndStart(accountId,plan,currentReview.activation)
            : await trading.approveEntry(accountId,plan,key,account.watch_v1?currentReview?.activation:undefined));
          return;
        }
        if(initial){
          await confirmInitial(accountId,plan,key,initialReviews.current,trading);
          return;
        }
        const preview = await trading.preview(accountId, plan.id);
        if (marketDraft && preview.issues.includes("DEVIATION_LIMIT")) throw new Error("DEVIATION_LIMIT");
        if (preview.issues.length) throw new Error(preview.steps?.find(s => s.error?.message)?.error?.message || preview.issues.join("、"));
        if(preview.impact_digest!==impact?.impact_digest){
          setAccepted(undefined);setImpact(preview);throw new Error("请先核对托管影响，再次确认后生效");
        }
        const approved = await trading.approve(accountId, plan, key,impact?.impact_digest);
        if (w) await trading.control(accountId, approved, "activate", keys.current.start ||= crypto.randomUUID());
      }, deferredDraft)} className={marketDraft ? "draft-approve" : undefined}>{deferredDraft ? currentReview?.activation?.enabled ? startLabel : "批准计划" : initial?"批准并立即入场":w ? "批准并启用值守" : "批准当前版本"}</Button>}
      {marketDraft && !draftExpired && <Button variant="outline" disabled={draftDisabled || busy} onClick={() => void act("refreshEntry", async key => {
        const refreshed = await trading.refreshEntry(accountId, plan, key);
        updated(refreshed);
        setQuoteNotice(refreshed.version === plan.version ? "参考价已是最新报价。" :
          `已更新至 v${refreshed.version}。请核对参考入场价和止损。`);
      }, true)}>更新报价</Button>}
      {archiveAction && <Button variant="outline" disabled={((freshDraft || deferredArchive) ? draftDisabled : disabled) || busy} onClick={() => {
        if (freshDraft && !draftExpired) setArchiveConfirm(true);
        else void act("archive", key => trading.control(accountId, plan, "archive", key), freshDraft || deferredArchive);
      }}>
        {freshDraft ? "归档草稿" : "核对后归档"}
      </Button>}
      {archiveAction && <Button variant="ghost" disabled={((freshDraft || deferredArchive) ? draftDisabled : disabled) || busy}
        onClick={() => setVoidConfirm(true)}>作废并归档</Button>}
      {canActivate && !filledEntry && <Button variant={waitingForApproval ? "outline" : "default"} disabled={activationBlocked || (deferredStart ? draftDisabled : disabled) || busy} onClick={() => void act("activate", async key => {
        updated(await trading.control(accountId, plan, "activate", key));
      }, deferredStart)}>
        {stopped ? "恢复动态管理" : paused ? "恢复新增入场" : deferredStart || w ? "启动值守" : "激活批准计划"}
      </Button>}
    </div>, footer)}
    {archiveConfirm && freshDraft && <MobileConfirm title="归档这份草稿？"
      description="草稿将移到历史，保留参阅。"
      actionLabel="确认归档" onClose={() => setArchiveConfirm(false)} onAccept={() => {
        setArchiveConfirm(false);
        void act("archive", key => trading.control(accountId, plan, "archive", key), true);
      }} />}
    {voidConfirm && <MobileConfirm title="作废并归档这份计划？"
      description="保留计划、指令和核对记录，并从正常交易复盘中排除。"
      actionLabel="作废并归档" onClose={() => setVoidConfirm(false)} onAccept={() => {
        setVoidConfirm(false);
        void act("void", key => trading.control(accountId, plan, "archive", key, "voided"), freshDraft || deferredArchive);
      }} />}
  </div>;
}

function NotificationStatus({authorized}:{authorized:boolean}){
  const { api,virtual } = useTradingEnvironment();
  const [status,setStatus]=useState("外部通道状态待核实");
  useEffect(()=>{
    if(!authorized||virtual)return;
    const controller=new AbortController();
    api("/health",undefined,controller.signal).then(parseHealth).then(h=>{
      if(controller.signal.aborted)return;
      if(h.ntfy_configured===false)setStatus("外部通知未配置");
      else if(h.delivery_enabled===false)setStatus("外部通知未启用");
      else if(h.ntfy_configured && h.delivery_enabled)setStatus("已启用外部通知，送达需另行核实");
    }).catch(()=>{ /* A failed health check cannot establish delivery. */ });
    return ()=>controller.abort();
  },[authorized]);
  if(virtual)return <p>模拟通知 · 不外发</p>;
  return <p>站内通知 · {authorized?status:"未授权外部通知"}</p>;
}
