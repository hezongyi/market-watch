import { useState, type ReactNode } from "react";
import { ChevronRight } from "lucide-react";
import { displayTime } from "../displayTime";
import { stopText, useStopPrice } from "./CandleStopFields";
import { distanceSize, distanceUnit } from "./directOpenSizing";
import EntryChart from "./EntryChart";
import { entryPreview, useEntryBars } from "./entryPreview";
import { trendAt } from "./PlanCandleChart";
import { modules } from "./PlanOverview";
import { reasons } from "./planPresentation";
import type { Account, Plan, Spec, Step } from "./trading";
import { useEntryOffset } from "./useEntryOffset";

type Props = {
  account: Account;
  plan: Plan;
  step: Step;
  live: boolean;
  pending: boolean;
  summary(spec: Spec): ReactNode;
};

export default function EntryWatch({account, plan, step, live, pending, summary}: Props) {
  const [expanded, setExpanded] = useState("");
  const spec = plan.approved_spec!;
  const order = step.intent;
  const symbol = order.symbol;
  const side = order.order_type?.startsWith("buy") ? "buy" : "sell";
  const signal = step.condition?.signal;
  const capture = step.condition?.capture;
  const trend = signal?.basis === "trend";
  const source = signal ?? capture ?? step.stop_source ?? account.capture_sources?.[symbol];
  const frame = signal?.timeframe ?? capture?.timeframe ?? step.initial_stop_v1?.timeframe ?? "H4";
  const points = signal?.points ?? [];
  const chart = useEntryBars(source, frame, points[0]?.start, live, {keepPreview:true});
  const bars = chart.bars ?? [];
  const last = bars.at(-1);
  const buffer = capture?.entry_offset_v1;
  const period = signal?.offset_atr_period ?? (buffer?.enabled ? buffer.period : 14);
  const useAtr = (trend && !!signal?.multiplier) || (!!capture && buffer?.enabled !== false);
  const atr = useEntryOffset(live && useAtr && frame !== "M1", account.id, symbol,
    source?.revision_id, frame, period, last?.end);
  const evidence = plan.conditions?.find(c=>c.version===plan.approved_version && c.step_id===step.id)?.evidence;
  const frozen = evidence?.frozen_trigger;
  const market = order.order_type === side;
  const inputs: Parameters<typeof entryPreview>[0] = {
    account, symbol, side, timeframe:frame, points, target:order.price ?? "", sl:step.capture_fixed_sl ?? order.sl ?? "",
    mode:trend ? "trend" : capture ? "capture" : "pending",
    overrideStop:!!(step.initial_stop_v1 || step.capture_fixed_sl), tp:order.tp ?? "",
    offset:trend && !!signal?.multiplier, captureOffset:buffer?.enabled ?? true,
    atrPeriod:period, authoritative:useAtr && frame!=="M1" ? atr ?? {} : undefined,
    multiplier:signal?.multiplier ?? (buffer?.enabled ? buffer.multiplier : "0.3"), above:signal?.direction==="above",
    onClose:market || capture?.trigger==="close", deviation:order.max_deviation,
    budget:order.sizing==="risk_budget_usd_v1", lots:order.lots ?? "", loss:order.max_loss_usd,
    risk:spec.max_account_risk_usd, groupLimit:spec.group_budget_usd, online:live,
  };
  const entry = Number(frozen?.threshold ?? entryPreview(inputs,bars).entry);
  const sizing = entry>0 && Number.isFinite(entry) ? {
    price:entry.toFixed(10), rule_version:order.rule_version, market:inputs.onClose, dynamic:inputs.budget,
    lots:inputs.lots, max_loss_usd:inputs.loss, max_account_risk_usd:inputs.risk,
    max_deviation:inputs.deviation, tp:order.tp || undefined, group_budget_usd:spec.group_budget_usd,
    exits:spec.steps.filter(s=>s.intent.action==="close" && s.intent.position_step===step.id &&
      (s.portions || s.intent.original_fraction || s.intent.lots)).map(s=>({
        portions:s.portions, original_fraction:s.intent.original_fraction, lots:s.intent.lots,
      })),
  } : undefined;
  const root = useStopPrice(account.id,symbol,side,live ? step.stop_source?.revision_id : undefined,
    step.initial_stop_v1,sizing);
  const preview = entryPreview({...inputs,sl:root?.sl ?? inputs.sl},bars);
  const px = (value?:number|string)=>Number(value)>0 ? Number(value).toFixed(preview.digits) : "—";
  const quote = preview.quote;
  const bid = Number(quote?.bid);
  const distance = Math.abs(bid-entry)/distanceSize(symbol);
  const line = trend ? trendAt(bars,points,bars.length-1) : undefined;
  const nextLine = trend && last ? trendAt(bars,points,bars.length) : undefined;
  const supervision = plan.supervision;
  const closeAt = evidence?.next_check;
  const active = plan.state==="active";
  const estimate = step.initial_stop_v1 ? root?.budget : undefined;
  const lots = estimate?.lots ?? (!step.initial_stop_v1 ? preview.estimate?.lots : undefined);
  const risk = estimate?.worst_risk ?? (!step.initial_stop_v1 ? preview.estimate?.risk : undefined);
  const waiting = evidence?.input_waiting;
  const tick = account.snapshot.instruments?.find(i=>i.symbol===symbol)?.tick_size;
  const ruleText = plan.approved_entry_summary?.text ?? plan.entry_summary?.text;
  return <div className="oms-overview entry-watch" aria-label="入场值守">
    <section className="hero">
      <div className="focus">
        <div className="spread"><b className="kicker">{pending?"等待成交":frozen?"收盘已触发":"入场条件"}</b>
          <small>{!live?"上次记录":waiting?"等待核验":supervision?.status==="watching"?"值守中":""}</small></div>
        <div className="entry-watch-prices">
          <span><small>当前 Bid</small><strong>{px(bid)}</strong></span>
          <span><small>{frozen?"触发门槛":trend?"收盘参考门槛":"参考入场"}</small><strong>{px(entry)}</strong></span>
          <span><small>距门槛</small><strong>{Number.isFinite(distance)&&entry>0?distance.toFixed(1)+" "+distanceUnit(symbol):"—"}</strong></span>
        </div>
        {trend && <small>{frame} 趋势线 {px(line)}{signal?.multiplier &&
          (inputs.above?" + ":" − ")+signal.multiplier+" × ATR"+period} · 每根收盘重算</small>}
        {nextLine && !frozen && <p>下一根线价 {px(nextLine)}{signal?.multiplier?" · 偏移按届时 ATR 计算":""}</p>}
        {waiting && <p role="status">{evidence.input_reason || reasons[waiting] || "等待行情核验"}</p>}
        {active && closeAt && !frozen && <p>{waiting?"下次重试":"下次评估"}　{displayTime(closeAt,true)}</p>}
        {frozen?.execution_deadline && <p>执行窗口截止　{displayTime(frozen.execution_deadline,true)}</p>}
        {supervision?.last_checked_at && <small>最近检查 {displayTime(supervision.last_checked_at,true)}</small>}
        {evidence?.evaluated_close ? <p>最近评估 {displayTime(evidence.evaluated_close,true)} · 收盘 {px(evidence.evaluated_price)} · 门槛 {px(evidence.evaluated_level)}</p>
          : active && signal && market && !frozen && !waiting && <small> · 等待首次收盘评估</small>}
        {evidence?.skipped_close && <p>{displayTime(evidence.skipped_close,true)} 未执行 · {evidence.skipped_reason}</p>}
      </div>
      {source && live && <EntryChart symbol={symbol} timeframe={frame} ruleFrame={frame} side={side}
        bars={chart.bars} previous={chart.previous} loadError={chart.failed} empty={chart.empty} retry={chart.retry}
        points={trend?points:undefined} source={source} tick={tick} context={plan.id+":"+plan.approved_version}
        online={live} actions={[]} preview={{...preview,entry}}/>}
      <div className="focus">
        <div className="spread"><b>入场预估</b><small>单笔上限 {order.max_loss_usd} USD</small></div>
        <div className="entry-watch-prices">
          <span><small>预计手数</small><strong>{lots?Number(lots):"—"}</strong></span>
          <span><small>初始止损</small><strong>{px(preview.stop)}</strong></span>
          <span><small>风险 · USD</small><strong>{risk?Number(risk).toFixed(2):"—"}</strong></span>
        </div>
        {step.initial_stop_v1 && <small>{stopText(step.initial_stop_v1,side==="buy")}</small>}
        {(root?.message || root?.budget_error) && <p>{root.message || root.budget_error}</p>}
        {spec.entry_deadline && <p>入场截止　{displayTime(spec.entry_deadline,true)}</p>}
      </div>
    </section>
    <div className="spread"><strong>计划规则</strong><small>当前 v{plan.approved_version}</small></div>
    <section className="group">
      {modules.map(([key,title,Icon])=>{
        const items=spec.steps.filter(item=>(item.defensive?"protection":item.module)===key);
        const guard=key==="protection" && capture?.protect_fill;
        const open=expanded===key;
        return <div className="rule" key={key}>
          <button type="button" className="row" aria-expanded={open} data-tone={key==="entry"?"waiting":undefined}
            onClick={()=>setExpanded(open?"":key)}>
            <Icon size={19}/><span><b>{title}</b>{key==="entry"&&<small>{ruleText}</small>}</span>
            <span className="rowVal">{key==="entry"?pending?"已挂单":frozen?"已触发":"已配置":items.length?items.length+" 项":guard?"成交柱保护":"未设置"}</span><ChevronRight size={16}/>
          </button>
          {open && <div className="proof">
            {guard && <p>成交柱收盘后核对保护止损</p>}
            {key==="entry" && points.map((p,i)=><p key={p.start}>{i?"B":"A"} · {displayTime(p.start,true)} · {p.price}</p>)}
            {items.length ? summary({...spec,steps:items}) : !guard && <p>本计划未设置{title}规则</p>}
          </div>}
        </div>;
      })}
    </section>
  </div>;
}
