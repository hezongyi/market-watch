import {ReplayChart} from "./OrderChart";
import { TradingCard } from "./EntryRows";
import type {MonthlySelection} from "./MonthlyPnl";
import {Fragment, useCallback, useEffect, useRef, useState, type RefObject} from "react";
import {LoaderCircle, X} from "lucide-react";
import {Button} from "../components/ui/button";
import MobileSheet from "../MobileSheet";
import {api, errorMessage} from "../../api";
import {brokerDay, decimalPlaces, displayDecimal, money} from "./format";
import {historyQuery, type HistoryFilters} from "./ArchiveFilters";
import { Profit } from "./TradingOrderList";
import "./archive.css";
import {PositionOrigin, type PositionInfo} from "./PositionOrigin";
import type {Account} from "./trading";

export type ArchivedTrade = {id:string; account_id:string; account_source?:{broker:string;login:string;currency?:string|null}; ticket:string; kind:string; side?:string; symbol:string; lots?:string;
  opened?:string; ended?:string; open_price?:string;close_price?:string;sl?:string;tp?:string;profit?:string;net?:string;
  amount?:string;commission?:string;swap?:string;tax?:string;currency?:string;sources:string[];
  position?: PositionInfo; missing_fields?: string[];
  plan_references?:{plan_id:string;step_id?:string;relation:string;evidence_kind:string;title?:string}[];
  chart?:{symbol?:string;reason?:string;source?:string;open_ms?:number;close_ms?:number}};
type Totals = {total:string;closed_count:number;unknown_count:number;source_pl_count:number;
  unresolved_time_count:number;daily:Record<string,string|null>};
type Page = {items:ArchivedTrade[];next_cursor:string|null};
type State = Page & {query:string;loaded:boolean;loading:boolean;error:string};
const labels:Record<string,string>={cash:"资金流水",cancelled:"已撤销",ended_pending:"历史挂单",position:"持仓",closed:"已平仓"};
const sourceLabel:Record<string,string>={workbook:"手工订单簿",statement:"券商结单",bridge:"MT4 桥接"};

// Archive timestamps can lack an offset. Preserve the broker's date instead
// of parsing in the phone's timezone and shifting the trade across midnight.
function brokerStamp(order: ArchivedTrade) {
  const raw = order.ended || order.opened || "";
  const match = /^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?/.exec(raw);
  return { day: match?.[1] || "日期待核对", time: match?.[2] };
}

function ArchiveRow({ order, open, showAccountSource=false }: { order: ArchivedTrade; open(): void; showAccountSource?:boolean }) {
  const { day, time } = brokerStamp(order);
  const cash = order.kind === "cash";
  const digits = Math.max(decimalPlaces(order.open_price), decimalPlaces(order.close_price));
  const amount = money(cash ? order.amount : order.net ?? order.profit);
  const signed = cash || order.kind === "closed";
  const tone = !signed || amount === "0.00" ? undefined
    : amount.startsWith("−") ? "loss" : /^\d/.test(amount) ? "gain" : undefined;
  return <button type="button" className="archive-list-row" aria-haspopup="dialog" onClick={open}>
    <span>
      <span className="archive-order-identity">
        <strong>{cash ? "资金流水" : order.symbol || labels[order.kind] || order.kind}</strong>
        {order.side && <small data-side={order.side.split("_")[0]}>
          {order.side.replaceAll("_", " ")}{order.lots != null && ` ${displayDecimal(order.lots, 2)}`}
        </small>}
      </span>
      <b data-pnl={tone}>{signed ? (tone === "gain" ? "+" : "") + amount : labels[order.kind] || order.kind}</b>
    </span>
    <small>
      <span className="archive-order-prices">
        {cash ? "#" + order.ticket : order.open_price != null ? displayDecimal(order.open_price, digits) : null}
        {order.close_price != null && (order.open_price != null ? " → " : "") + displayDecimal(order.close_price, digits)}
      </span>
      {showAccountSource&&order.account_source&&<span className="archive-order-account">{order.account_source.broker} · {order.account_source.login}</span>}
      <time><span className="sr-only">{day} </span>{time}</time>
    </small>
  </button>;
}

export function ArchiveFacts({ order }: { order: ArchivedTrade }) {
  const cash = order.kind === "cash";
  const digits = Math.max(decimalPlaces(order.open_price), decimalPlaces(order.close_price));
  const events = [
    ["入场时间", cash ? null : order.opened, order.open_price],
    [cash ? "发生时间" : order.kind === "closed" ? "平仓时间" : "结束时间", cash ? order.ended ?? order.opened : order.ended, order.close_price],
  ].filter(([, at, value]) => at != null || value != null);
  const facts = [
    ["订单编号", order.ticket], ["所载止损", order.sl], ["所载止盈", order.tp],
    ["交易盈亏", order.profit != null ? money(order.profit) : null], ["佣金", order.commission != null ? money(order.commission) : null],
    ["税费", order.tax != null ? money(order.tax) : null],
    ["隔夜利息", order.swap != null ? money(order.swap) : null], ["来源", order.sources.map(source => sourceLabel[source] || source).join("、")],
  ];
  return <div className="archive-detail">
    <div className="archive-detail-head">
      <strong>{order.symbol || labels[order.kind]}</strong>
      {!cash && <span>{order.side?.replaceAll("_", " ")} {order.lots != null && displayDecimal(order.lots, 2)} · {labels[order.kind]}</span>}
    </div>
    {(cash || order.kind==="closed") && <TradingCard>
      <small>{cash ? "资金金额" : "已实现净盈亏"} {order.currency}</small>
      <strong className="archive-amount">{cash ? (order.amount!=null ? money(order.amount) : "待核对")
        : order.net!=null && !order.missing_fields?.length ? <Profit value={order.net}/> : "净额待核对"}</strong>
      {!cash && order.open_price!=null && order.close_price!=null &&
        <span>{displayDecimal(order.open_price,digits)} → {displayDecimal(order.close_price,digits)}</span>}
    </TradingCard>}
    {events.length > 0 && <TradingCard title={cash?"流水信息":"交易信息"}>
      <ol className="archive-timeline">
        {events.map(([label, at, value]) => <li key={label}>
          <span>{label}{at && <time>{at}</time>}</span>
          {value != null && <strong>{displayDecimal(value, digits)}</strong>}
        </li>)}
      </ol>
    </TradingCard>}
    <TradingCard title={cash?"来源":"费用与来源"}>
    <dl className="mobile-facts">
      {facts.filter(([,value]) => value != null).map(([label,value]) =>
        <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
    </TradingCard>
  </div>;
}

export default function ArchivePanel({account, filters, refresh, online, active, surface, openChart, openPlan, monthly, clearMonth}:{
  monthly?:MonthlySelection; clearMonth():void; account:Account; filters:HistoryFilters; refresh:number; online:boolean; active:boolean;
  surface:RefObject<HTMLDivElement|null>; openChart(t:ArchivedTrade):void; openPlan(id:string):void;
}) {
  const query = monthly ? new URLSearchParams({year:String(monthly.year),month:String(monthly.month),mode:monthly.mode}) : historyQuery(filters);
  query.set("account_id", account.archive_account_ids?.[0] ?? account.id);
  account.archive_account_ids?.forEach(id=>query.append("account_ids",id));
  const endpoint = monthly ? "/trading/equity/monthly/orders?" : "/trading/archive/orders?";
  const serial = query.toString();
  const [summary,setSummary]=useState<{query:string;data:Totals}>();
  const totals=summary?.query===serial && !monthly ? summary.data : undefined;
  useEffect(()=>{
    if(!active || !online || monthly || filters.group!=="closed")return;
    const controller=new AbortController();
    void api<Totals>("/trading/archive/pnl?"+serial+"&daily=true",undefined,controller.signal)
      .then(data=>{if(!controller.signal.aborted)setSummary(data.daily?{query:serial,data}:undefined);})
      .catch(()=>{if(!controller.signal.aborted)setSummary(undefined);});
    return ()=>controller.abort();
  },[active,online,monthly,filters.group,serial,refresh]);
  const empty = ():State => ({query:serial, items:[], next_cursor:null, loaded:false, loading:false, error:""});
  const [state, setState] = useState<State>(empty);
  const current = useRef(state); current.current = state;
  const request = useRef<AbortController|null>(null), loaded = useRef({serial:"", refresh:-1});
  const sentinel = useRef<HTMLDivElement>(null), failedCursor = useRef<string | undefined>(undefined);
  const [selected, select] = useState<ArchivedTrade>();
  const [detailError, setDetailError] = useState("");
  const page = state.query === serial ? state : empty();
  const load = useCallback(async (cursor?:string) => {
    if (!active || !online || request.current) return;
    const controller = new AbortController(); request.current = controller; failedCursor.current = cursor;
    setState(old => ({...(old.query === serial ? old : empty()), loading:true, error:""}));
    const params = new URLSearchParams(serial);
    if (cursor) params.set("cursor", cursor);
    try {
      const result = await api<Page>(endpoint + params, undefined, controller.signal);
      if (controller.signal.aborted) return;
      if(!cursor)loaded.current={serial,refresh};
      setState(old => {
        const previous = cursor && old.query === serial ? old.items : [];
        const ids = new Set(previous.map(item => `${item.account_id}:${item.id}`));
        return {...result, query:serial, loaded:true, loading:false, error:"",
          items:[...previous, ...result.items.filter(item => !ids.has(`${item.account_id}:${item.id}`))]};
      });
    } catch (error) {
      if (!controller.signal.aborted) setState(old => ({...old, loading:false, error:errorMessage(error)}));
    } finally {if (request.current === controller) request.current = null;}
  }, [serial, active, online, endpoint, refresh]);
  useEffect(() => {
    if (active && online && (loaded.current.serial !== serial || loaded.current.refresh !== refresh || !current.current.loaded)) {
      void load();
    }
    return () => {
      request.current?.abort(); request.current = null;
      setState(old => old.loading ? {...old, loading:false} : old);
    };
  }, [serial, refresh, online, active, load]);
  useEffect(() => {
    if (!active || !online || selected || page.loading || page.error || !page.next_cursor || !sentinel.current || !surface.current) return;
    const observer = new IntersectionObserver(entries => {
      if (entries.some(entry => entry.isIntersecting)) void load(page.next_cursor!);
    }, {root:surface.current, rootMargin:"0px 0px 220px 0px"});
    observer.observe(sentinel.current);
    return () => observer.disconnect();
  }, [active, online, selected, page.loading, page.error, page.next_cursor, surface, load]);
  useEffect(() => {
    if (!selected || !online || !active) return;
    const controller = new AbortController(); setDetailError("");
    const sourceAccountId=selected.account_id||account.id;
    void api<ArchivedTrade>("/trading/archive/detail?" + new URLSearchParams({account_id:sourceAccountId, id:selected.id}), undefined, controller.signal)
      .then(result => {if (!controller.signal.aborted) select(result);})
      .catch(error => {if (!controller.signal.aborted) setDetailError(errorMessage(error));});
    return () => controller.abort();
  }, [account.id, selected?.id, selected?.account_id, online, active]);
  return <section className="archive-panel" aria-label="历史记录">
    {monthly && <><Button variant="outline" onClick={clearMonth} aria-label="清除月份筛选">{monthly.year}年{monthly.month}月 · {monthly.mode==="equity"?"当月相关订单":"当月已平仓"}<X data-icon="inline-end"/></Button>{monthly.mode==="equity"&&<p className="monthly-related-note">列表金额为整笔已实现盈亏，并非当月贡献。</p>}</>}
    {!!totals?.closed_count && page.loaded && <div className="archive-realized">
      <span><b>{totals.unknown_count?"已知盈亏":totals.source_pl_count?"已实现盈亏":"本期净盈亏"}</b>
        <small>{totals.closed_count} 笔{totals.unknown_count>0&&" · "+totals.unknown_count+" 笔金额待核对"}
          {totals.source_pl_count>0&&" · 含来源盈亏"}{totals.unresolved_time_count>0&&" · 未计时间不明记录"}</small></span>
      <strong>{totals.unknown_count===totals.closed_count?"待核对":<Profit value={totals.total}/>}</strong>
    </div>}
    {!online&&!page.items.length&&<p className="trading-empty">离线时暂无订单历史，联网后自动加载。</p>}
    {online && !page.items.length && page.loaded && !page.loading && !page.error && <p className="trading-empty">暂无对应记录</p>}
    {page.items.map((order, index) => {
      const { day } = brokerStamp(order);
      const newDay = index === 0 || brokerStamp(page.items[index - 1]).day !== day;
      return <Fragment key={`${order.account_id}:${order.id}`}>
        {newDay && <h3 className="archive-day">{brokerDay(day)}
          {totals?.daily[day]!=null&&<Profit value={totals.daily[day]}/>}</h3>}
        <ArchiveRow order={order} showAccountSource={!!account.archive_account_ids} open={() => {setDetailError(""); select(order);}} />
      </Fragment>;
    })}
    <div className="archive-load-status" ref={sentinel} aria-live="polite" aria-busy={page.loading}>
      {page.loading ? <LoaderCircle className="archive-loading" aria-label="正在加载历史记录" /> : online && page.error
        ? <Button variant="ghost" disabled={!online} onClick={() => void load(failedCursor.current)}>加载失败，点此重试</Button>
        : page.loaded && page.items.length > 0 && !page.next_cursor ? <small>已显示全部记录</small> : null}
      {page.error && <span className="sr-only" role="alert">{page.error}</span>}
    </div>
    <MobileSheet title={selected?.kind === "cash" ? "资金流水详情" : "历史订单详情"} open={!!selected} close={() => select(undefined)}>
      {selected && <><ArchiveFacts order={selected} />
        {account.archive_account_ids&&selected.account_source&&<p className="more-description">{selected.account_source.broker} · {selected.account_source.login}</p>}
        {!!selected.missing_fields?.length && <p className="more-description">费用或盈亏记录不完整，净额待核对。</p>}
        {selected.position && !account.archive_account_ids && <PositionOrigin plans={account.plans} position={selected.position}
          open={id => {select(undefined); openPlan(id);}}/>}
        {!account.archive_account_ids&&!selected.position && !!selected.plan_references?.length&&<div className="archive-plan-links"><strong>可核实的计划关联</strong>{selected.plan_references.map(ref=><Button key={ref.plan_id} variant="outline" onClick={()=>{select(undefined);openPlan(ref.plan_id);}}>{ref.title||"查看关联计划"}</Button>)}</div>}
        {detailError && <p className="mobile-inline-error" role="alert">{detailError}</p>}
        {selected.kind==="closed"&&selected.chart&&<ReplayChart trade={selected} online={online}/>}
        {selected.kind === "closed" && (selected.chart?.reason ? <p className="trading-empty">{selected.chart.reason}</p> :
          <Button variant="outline" disabled={!online || !selected.chart?.symbol || !selected.open_price || !selected.close_price} onClick={() => openChart(selected)}>查看成交图表</Button>)}</>}
    </MobileSheet>
  </section>;
}
