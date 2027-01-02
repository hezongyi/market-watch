import { useTradingEnvironment } from "./environment";
import PlanNextCard, {type NextProps} from "./PlanNextCard";
import { useState, type ReactNode } from "react";
import { ChevronRight } from "lucide-react";
import { displayLocalTime, displayTime } from "../displayTime";
import { stopText, useStopPrice } from "./CandleStopFields";
import { fresh, distanceSize, distanceUnit } from "./directOpenSizing";
import EntryChart from "./EntryChart";
import { entryPreview, useEntryBars } from "./entryPreview";
import { trendAt } from "./PlanCandleChart";
import { modules } from "./PlanOverview";
import { reasons } from "./planPresentation";
import { phases, type Account, type Plan, type Spec, type Step } from "./trading";
import { useEntryOffset } from "./useEntryOffset";

type Props = {
  account: Account;
  plan: Plan;
  step: Step;
  live: boolean;
  pending: boolean;
  header: ReactNode;
  nextCard?:NextProps;
  ticketSummary?: ReactNode;
  summary(spec: Spec): ReactNode;
};

export default function EntryWatch({account, plan, step, live, pending, header, ticketSummary, summary,nextCard}: Props) {
  const { now: businessNow } = useTradingEnvironment();
  const [expanded, setExpanded] = useState("");
  const spec = plan.approved_spec!;
  const order = step.intent;
  const symbol = order.symbol;
  const side = order.order_type?.startsWith("buy") ? "buy" : "sell";
  const signal = step.condition?.signal;
  const capture = step.condition?.capture;
  const rolling = !!signal?.trend_pending_v1;
  const trend = signal?.basis === "trend";
  const source = signal ?? capture ?? step.stop_source ?? account.capture_sources?.[symbol];
  const frame = signal?.timeframe ?? capture?.timeframe ?? step.initial_stop_v1?.timeframe ?? "H4";
  const points = signal?.points ?? [];
  const chart = useEntryBars(source, frame, points[0]?.start, live, {keepPreview:true,snapshot:true});
  const bars = chart.bars ?? [];
  const last = bars.at(-1);
  const buffer = capture?.entry_offset_v1;
  const period = signal?.offset_atr_period ?? (buffer?.enabled ? buffer.period : 14);
  const useAtr = (trend && !!signal?.multiplier) || (!!capture && buffer?.enabled !== false);
  const needsAtr = useAtr && frame !== "M1";
  const atr = useEntryOffset(live && needsAtr && !!last, account.id, symbol,
    source?.revision_id, frame, period, last?.end);
  const evidence = plan.conditions?.find(c=>c.version===plan.approved_version && c.step_id===step.id)?.evidence;
  const frozen = evidence?.frozen_trigger;
  const market = order.order_type === side;
  const inputs: Parameters<typeof entryPreview>[0] = {
    account, symbol, side, timeframe:frame, points, target:order.price ?? "", sl:step.capture_fixed_sl ?? order.sl ?? "",
    mode:trend ? "trend" : capture ? "capture" : "pending",
    overrideStop:!!(step.initial_stop_v1 || step.capture_fixed_sl), tp:order.tp ?? "",
    offset:trend && !!signal?.multiplier, captureOffset:buffer?.enabled ?? true,
    atrPeriod:period, authoritative:needsAtr ? atr ?? {} : undefined,
    multiplier:signal?.multiplier ?? (buffer?.enabled ? buffer.multiplier : "0.3"), above:signal?.direction==="above",
    onClose:market || capture?.trigger==="close", deviation:order.max_deviation,
    budget:order.sizing==="risk_budget_usd_v1", lots:order.lots ?? "", loss:order.max_loss_usd,
    risk:spec.max_account_risk_usd, groupLimit:spec.group_budget_usd, online:live,
  };
  const broker = rolling ? plan.watch?.broker : undefined;
  const target = rolling ? plan.watch?.target : undefined;
  const hasTicket = rolling && !!plan.watch?.ticket;
  const entry = Number(target?.price ?? frozen?.threshold ?? entryPreview(inputs,bars,businessNow()).entry);
  const sizing = entry>0 && Number.isFinite(entry) ? {
    price:entry.toFixed(10), rule_version:order.rule_version, market:inputs.onClose, dynamic:inputs.budget,
    lots:inputs.lots, max_loss_usd:inputs.loss, max_account_risk_usd:inputs.risk,
    max_deviation:inputs.deviation, tp:order.tp || undefined, group_budget_usd:spec.group_budget_usd,
    exits:spec.steps.filter(s=>s.intent.action==="close" && s.intent.position_step===step.id &&
      (s.portions || s.intent.original_fraction || s.intent.lots)).map(s=>({
        portions:s.portions, original_fraction:s.intent.original_fraction, lots:s.intent.lots,
      })),
  } : undefined;
  // Wait for the first entry estimate so the initial stop and sizing arrive together.
  // On unavailable inputs the stop is still useful on its own.
  const loadingEntry = (trend || capture) && !!source && !chart.failed && !chart.empty &&
    (!last || (needsAtr && !atr));
  const sample = useStopPrice(account.id,symbol,side,live && !frozen && !loadingEntry ? step.stop_source?.revision_id ?? (rolling?signal?.revision_id:undefined) : undefined,
    step.initial_stop_v1,sizing,rolling?signal:undefined,rolling?order.sl:undefined);
  const root: typeof sample = frozen ? evidence?.frozen_stop ?? frozen.stop_evidence : sample;
  const preview = entryPreview({...inputs,sl:step.initial_stop_v1 ? root?.sl ?? "" : inputs.sl},bars,businessNow());
  const px = (value?:number|string)=>Number(value)>0 ? Number(value).toFixed(preview.digits) : "—";
  const quote = preview.quote;
  const ask = side==="buy" && !market && (!capture || spec.entry_policy?.mode==="touch_v1");
  const currentPrice = live && fresh(quote,businessNow()) ? Number(ask ? quote?.ask : quote?.bid) : NaN;
  const actual=plan.workflow?.watch_orders?.filter(o=>o.status==="pending")??[];
  const price=actual.length===1&&plan.workflow?.watch_reliable?Number(actual[0].open_price):NaN;
  const directionSign=(ask?1:-1)*(order.order_type?.endsWith("_limit")?-1:1);
  const distance = (rolling?directionSign*(price-currentPrice):Math.abs(currentPrice-entry))/distanceSize(symbol);
  const wf=plan.workflow;
  const update=wf?.touch_update;
  const records=plan.commands.filter(c=>c.version===plan.approved_version && c.payload.symbol===symbol &&
    (c.payload.action==="open" || c.payload.action==="cancel" || (c.payload.action==="modify" && c.payload.price)))
    .sort((a,b)=>(b.updated_at??0)-(a.updated_at??0));
  const unknown=wf?.in_flight?.length||wf?.phase==="unknown"||Number(wf?.touch_progress?.unknown)>0||
    wf?.touch_progress?.awaiting_snapshot||plan.broker_review?.unresolved_commands?.length||
    records.some(c=>["unknown","accepted","dispatched","executing"].includes(c.state));
  const changing=plan.watch?.cancelling||plan.watch?.reprice_id;
  const interruption=wf?.watch_gap;
  const gapTime=interruption?.since ? displayTime(interruption.since,true) : undefined;
  const rejected=wf?.phase==="rejected"||Number(wf?.touch_progress?.rejected)>0;
  const checked=live&&wf?.watch_reliable&&!wf.position_conflict&&wf.watch_verified_at&&businessNow()>=wf.watch_verified_at&&businessNow()-wf.watch_verified_at<15000;
  const crossed=actual.some(o=>directionSign*(Number(o.open_price)-currentPrice)<=0);
  const reason=wf?.interruption||update?.failure_reason||evidence?.input_waiting||wf?.reason_code;
  const explanation=unknown?"有指令待确认，请先查原指令和券商票据，勿重复提交。":
    changing?"正在改撤挂单，原单仍可能成交。请先核对券商回执。":
    wf?.touch_progress?.triggered?"已有触发记录，请核对逐票成交和剩余挂单。":
    rejected?"部分或全部入场被拒，请核对逐票记录。":
    !checked?"快照或归属待核实，暂不能确认当时是否挂出。":
    !actual.length?"当前未核实到活动挂单。请核对上次评估、挂单距离和撤换记录。":
    !Number.isFinite(currentPrice)?"触发侧报价已过期，无法据此判断穿线。":
    crossed?"当前报价已触及至少一票挂价，成交回执待核对。":
    "当前触发侧报价尚未到实挂价。历史是否触价需核对当时逐笔报价。";
  const line = trend ? trendAt(bars,points,bars.length-1) : undefined;
  const nextLine = trend && last ? trendAt(bars,points,bars.length) : undefined;
  const supervision = plan.supervision;
  const closeAt = rolling ? plan.watch?.next_at : evidence?.next_check;
  const active = plan.state==="active";
  const estimate = step.initial_stop_v1 || rolling ? root?.budget : undefined;
  const lots = hasTicket ? target?.lots : estimate?.lots ?? (!rolling && !step.initial_stop_v1 ? preview.estimate?.lots : undefined);
  const risk = hasTicket ? target?.risk : estimate?.worst_risk ?? (!rolling && !step.initial_stop_v1 ? preview.estimate?.risk : undefined);
  const waiting = evidence?.input_waiting;
  const tick = account.snapshot.instruments?.find(i=>i.symbol===symbol)?.tick_size;
  const ruleText = plan.approved_entry_summary?.text ?? plan.entry_summary?.text;
  const stop = step.initial_stop_v1;
  const base = side==="buy" ? root?.low : root?.high;
  const gap = base && preview.stop>0 ? (preview.stop-Number(base))/distanceSize(symbol) : undefined;
  const timing = frozen?.execution_deadline ?? (active ? closeAt : undefined);
  const title = frozen ? "执行窗口截止" : waiting ? "下次重试" : "下次评估";
  const original = (
    <section className="hero watch-card" aria-label="计划状态">
      {ticketSummary?<div className="watch-block">{header}</div>:header}
      {spec.entry_policy?.mode==="touch_v1"&&<div className="watch-line">
        <span>长期有效（GTC） · 成交后管理至全部平仓</span>
        {plan.workflow?.touch_update?.evaluated_at&&<span>上次评估 {displayTime(plan.workflow.touch_update.evaluated_at,true)}</span>}
        {update?.overdue_since&&!["MARKET_CLOSED","OPENING_WAIT"].includes(wf?.reason_code??"")?<span>自 {displayTime(update.overdue_since,true)} 起等待更新{actual.length?"，旧挂单仍可能成交":""}</span>:
          plan.workflow?.touch_update?.next_due_at&&<span>下一次换柱 {displayTime(plan.workflow.touch_update.next_due_at,true)}</span>}
      </div>}
      {rolling&&plan.watch?.ticket&&<div className="watch-block">
        <strong>{plan.watch.cancelling?"正在撤单":plan.watch.reprice_id?"正在改价":"券商挂单"} · {plan.watch.ticket}</strong>
        {broker ? <div className="watch-line"><span>已挂 {px(broker.price)}</span>
          <span>止损 {px(broker.sl)}</span><span>{Number(broker.lots)} 手</span>
          <span>预计风险 {Number(broker.risk).toFixed(2)} USD · 含预留费 {Number(broker.fee).toFixed(2)}</span>
          <span>核实于 {displayLocalTime(broker.at)} · 确认撤换前仍可能成交</span></div>
          : <p role="status">待核对券商票据，勿重复提交</p>}
        {plan.watch.reason && <p>{reasons[plan.watch.reason] ?? plan.watch.reason}</p>}
      </div>}
      <div className="watch-block">
        <div className="entry-watch-prices">
          <span><small>当前 {ask?"Ask":"Bid"}</small><strong>{px(currentPrice)}</strong></span>
          <span><small>{rolling?"目标试算":frozen?"触发门槛":trend?"参考门槛":"参考入场"}</small><strong>{px(entry)}</strong></span>
          <span><small>{rolling?"距实挂":"距门槛"}</small><strong>{rolling&&distance<=0?"待核对":Number.isFinite(distance)&&entry>0?distance.toFixed(1)+" "+distanceUnit(symbol):"—"}</strong></span>
        </div>
        {!nextCard && source && live && <EntryChart symbol={symbol} timeframe={frame} ruleFrame={frame} side={side}
          bars={chart.bars} previous={chart.previous} loadError={chart.failed} empty={chart.empty} retry={chart.retry}
          points={trend?points:undefined} source={source} tick={tick} context={plan.id+":"+plan.approved_version}
          broker={broker} execution={rolling ? {side:ask?"Ask":"Bid",price:currentPrice}:undefined}
          stopBar={root} stopFrame={stop?.timeframe}
          online={live} actions={[]} preview={{...preview,entry,stop:target?Number(target.sl):preview.stop}}/>}
        {trend && !frozen && <div className="watch-line"><span>收盘线价 {px(line)}</span>
          {nextLine && <span>下一根线价 {px(nextLine)}</span>}</div>}
      </div>
      {ticketSummary&&<div className="watch-block">{ticketSummary}</div>}
      <div className="watch-block">
        <div className="entry-watch-prices">
          <span><small>预计手数</small><strong>{lots?Number(lots):"—"}</strong></span>
          <span><small>{stop ? frozen ? "锁定止损" : "试算止损" : "初始止损"}</small><strong>{px(target?.sl ?? preview.stop)}</strong></span>
          <span><small>{rolling?"目标风险":"风险"} · USD</small><strong>{risk?Number(risk).toFixed(2):"—"}</strong></span>
        </div>
        {target && <div className="watch-line">试算于 {displayLocalTime(target.at)} · 预计费用 {target.fee ? Number(target.fee).toFixed(2)+" USD" : "待核实"}
          <span>可用预算 {Number(target.available).toFixed(2)} USD · 其他风险 {Number(target.account_risk).toFixed(2)} USD</span>
          <span>限制因素 {({account:"账户额度",entry:"单笔额度",group:"交易组额度",fixed:"固定手数",margin:"保证金",contract:"合约上限",volume:"手数上限"} as Record<string,string>)[target.factor??""]??"待核实"}</span></div>}
        {hasTicket && !target && <p>等待核实替换后的风险和手数</p>}
        {stop && <div className="watch-line"><span>{stopText(stop,side==="buy")}</span></div>}
        {stop && base && <div className="watch-line"><span>{root?.historical?"历史":""}{side==="buy"?"低点":"高点"} {px(base)}</span>
          {gap!=null && <span>{gap===0?"偏移":gap>0?"向上":"向下"} {Math.abs(gap).toFixed(1)} {distanceUnit(symbol)}</span>}</div>}
        {(root?.message || root?.budget_error) && <p role="status">{root.message || root.budget_error}</p>}
      </div>
      {!waiting && atr?.message && <p role="status">{atr.message}</p>}
      {waiting && <p role="status">{evidence.input_reason || reasons[waiting] || "等待行情核验"}</p>}
      {evidence?.skipped_close && <p>{displayTime(evidence.skipped_close,true)} 未执行 · {evidence.skipped_reason}</p>}
      {account.watch_v1&&rolling&&order.order_type?.endsWith("_stop")&&<details className="watch-checks">
        <summary>为什么没有成交</summary>
        <p>{explanation}</p>
        {reason&&reasons[reason]&&<p>{reasons[reason]}</p>}
        <p>{frame} · {ask?"买入看 Ask":"卖出看 Bid"} · 图表穿线不代表券商已成交，不补追。</p>
        {points.map((p,i)=><p key={i}>锚点 {i+1} · {displayTime(p.start,true)} · {px(p.price)}</p>)}
        <p>最近投影 {px(update?.target?.price)}</p>
        <dl>
          {([["最近应复核",update?.latest_due_at],["实际评估",update?.evaluated_at],
             ["券商快照核实",update?.last_confirmed_at],["下次应复核",update?.next_due_at]] as const)
            .map(([label,stamp])=><div key={label}><dt>{label}</dt><dd>{stamp?displayTime(stamp,true):"尚未核实"}</dd></div>)}
        </dl>
        {gapTime&&<p>值守中断始于 {gapTime} · {interruption?.recovered_at?"连接已恢复，等待重新核验":"中断期间的报价覆盖待核实"}</p>}
        <p>{checked?"实挂":"上次快照"} · {actual.map(o=>"#"+o.ticket+" "+px(o.open_price)).join("、")||"无已确认票据"}</p>
        <p>当前 Bid {px(live&&fresh(quote,businessNow())?quote?.bid:undefined)} · Ask {px(live&&fresh(quote,businessNow())?quote?.ask:undefined)}</p>
        <p>当前报价不能证明此前是否触价。缺少连续报价时，请结合成交历史和过程记录核对。</p>
        {!!records.length&&<details><summary>本版挂单与改撤记录 · {records.length}</summary>
          {records.map(c=>{
            const sent=plan.timeline?.find(e=>e.command_id===c.id&&e.kind==="command_dispatched");
            const ticket=c.payload.ticket || (c.result?.order as {ticket?:string}|undefined)?.ticket;
            const why=String(c.result?.code??c.result?.reason??"");
            return <p key={c.id}>{c.payload.action==="open"?"挂单":c.payload.action==="modify"?"改价":"撤单"}
              {ticket&&" #"+ticket}{c.payload.price&&" · 申请价 "+px(c.payload.price)} · {phases[c.state]??"待核实"}
              {why&&" · "+(reasons[why]??why)}
              {sent&&<><br/>发送 {displayTime(sent.observed_at,true)}</>}
              {c.updated_at&&<><br/>更新 {displayTime(c.updated_at,true)}</>}
            </p>;
          })}
        </details>}
      </details>}
      <details className="watch-checks">
        <summary><span>{live?"值守检查":"上次记录"}</span>
          <span>{timing ? title+" "+displayLocalTime(timing) : supervision?.last_checked_at ? "最近检查 "+displayLocalTime(supervision.last_checked_at) : ""}</span><ChevronRight size={16}/></summary>
        <dl>
          {supervision?.last_checked_at && <div><dt>最近检查</dt><dd>{displayTime(supervision.last_checked_at,true)}</dd></div>}
          {evidence?.evaluated_close ? <>
            <div><dt>最近评估</dt><dd>{displayTime(evidence.evaluated_at ?? evidence.evaluated_close,true)}</dd></div>
            <div><dt>收盘 / 门槛</dt><dd>{px(evidence.evaluated_price)} / {px(evidence.evaluated_level)}</dd></div>
          </> : active && signal && market && !frozen && !waiting && <div><dt>最近评估</dt><dd>等待首次收盘评估</dd></div>}
          {timing && <div><dt>{title}</dt><dd>{displayTime(timing,true)}</dd></div>}
          {trend && !frozen && <div><dt>门槛更新</dt><dd>每根 {frame} 收盘重算{signal?.multiplier?"，使用当时 ATR"+period:""}</dd></div>}
          {stop && !stop.shift && signal && market && !frozen && <div><dt>止损取值</dt><dd>触发时按当时的 {stop.timeframe} 当前柱锁定</dd></div>}
          {stop && root?.atr && <div><dt>止损 ATR{stop.atr_period}</dt><dd>{px(root.atr)}</dd></div>}
          <div><dt>单笔上限</dt><dd>{order.max_loss_usd} USD</dd></div>
          {spec.entry_deadline && <div><dt>入场截止</dt><dd>{displayTime(spec.entry_deadline,true)}</dd></div>}
        </dl>
      </details>
    </section>);
  return <div className="oms-overview entry-watch" aria-label="入场值守">
    {nextCard?<><PlanNextCard {...nextCard} chart={chart}/>
      <details className="watch-checks"><summary>入场依据与券商核对<ChevronRight size={16}/></summary>{original}</details>
    </>:original}
    <div className="spread"><strong>计划规则</strong><small>当前 v{plan.approved_version}</small></div>
    <section className="group">
      {modules.map(([key,title,Icon])=>{
        const items=spec.steps.filter(item=>(item.defensive?"protection":item.module)===key);
        if(account.watch_v1&&key==="add"&&!items.length)return null;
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
