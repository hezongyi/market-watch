import type {MonthlySelection} from "./MonthlyPnl";
import {useCallback, useEffect, useRef, useState, type RefObject} from "react";
import {LoaderCircle, X} from "lucide-react";
import {Button} from "../components/ui/button";
import MobileSheet from "../MobileSheet";
import {api, errorMessage} from "../../api";
import {money, price} from "./format";
import {historyFiltered, historyQuery, historySummary, type HistoryFilters} from "./ArchiveFilters";
import type {Account} from "./trading";

export type ArchivedTrade = {id:string; account_id:string; ticket:string; kind:string; side?:string; symbol:string; lots?:string;
  opened?:string; ended?:string; open_price?:string;close_price?:string;sl?:string;tp?:string;profit?:string;net?:string;
  amount?:string;commission?:string;swap?:string;tax?:string;currency?:string;sources:string[];
  chart?:{symbol?:string;reason?:string;source?:string;open_ms?:number;close_ms?:number}};
type Page = {items:ArchivedTrade[];next_cursor:string|null};
type State = Page & {query:string;loaded:boolean;loading:boolean;error:string};
const labels:Record<string,string>={cash:"资金流水",cancelled:"已撤销",ended_pending:"历史挂单",position:"持仓",closed:"已平仓"};
const sourceLabel:Record<string,string>={workbook:"手工订单簿",statement:"券商结单",bridge:"MT4 桥接"};

export default function ArchivePanel({account, filters, refresh, online, active, surface, openChart, monthly, clearMonth, clearSymbol}:{
  monthly?:MonthlySelection; clearMonth():void; clearSymbol():void; account:Account; filters:HistoryFilters; refresh:number; online:boolean; active:boolean;
  surface:RefObject<HTMLDivElement|null>; openChart(t:ArchivedTrade):void;
}) {
  const query = monthly ? new URLSearchParams({year:String(monthly.year),month:String(monthly.month),mode:monthly.mode}) : historyQuery(filters); query.set("account_id", account.id);
  const endpoint = monthly ? "/trading/equity/monthly/orders?" : "/trading/archive/orders?";
  const serial = query.toString();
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
      setState(old => {
        const previous = cursor && old.query === serial ? old.items : [];
        const ids = new Set(previous.map(item => item.id));
        return {...result, query:serial, loaded:true, loading:false, error:"",
          items:[...previous, ...result.items.filter(item => !ids.has(item.id))]};
      });
    } catch (error) {
      if (!controller.signal.aborted) setState(old => ({...old, loading:false, error:errorMessage(error)}));
    } finally {if (request.current === controller) request.current = null;}
  }, [serial, active, online, endpoint]);
  useEffect(() => {
    if (active && online && (loaded.current.serial !== serial || loaded.current.refresh !== refresh || !current.current.loaded)) {
      loaded.current = {serial, refresh}; void load();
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
    void api<ArchivedTrade>("/trading/archive/detail?" + new URLSearchParams({account_id:account.id, id:selected.id}), undefined, controller.signal)
      .then(result => {if (!controller.signal.aborted) select(result);})
      .catch(error => {if (!controller.signal.aborted) setDetailError(errorMessage(error));});
    return () => controller.abort();
  }, [account.id, selected?.id, online, active]);
  return <section className="archive-panel" aria-label="历史记录">
    {monthly && <><Button variant="outline" onClick={clearMonth} aria-label="清除月份筛选">{monthly.year}年{monthly.month}月 · {monthly.mode==="equity"?"当月相关订单":"当月已平仓"}<X data-icon="inline-end"/></Button>{monthly.mode==="equity"&&<p className="monthly-related-note">列表金额为整笔已实现盈亏，并非当月贡献。</p>}</>}
    {!monthly && historyFiltered(filters) && <div className="archive-filter-summary-row">
      <p className="archive-filter-summary" title={historySummary({...filters,symbol:""})}>{historySummary({...filters,symbol:""})}</p>
      {filters.symbol&&<Button variant="outline" className="archive-symbol-chip" onClick={clearSymbol} aria-label={`清除 ${filters.symbol} 品种筛选`}>{filters.symbol}<X data-icon="inline-end" aria-hidden="true"/></Button>}
    </div>}
    {!page.items.length && page.loaded && !page.loading && !page.error && <p className="trading-empty">暂无对应记录</p>}
    {page.items.map(order => {
      const amount = order.kind === "cash" ? money(order.amount) : money(order.net ?? order.profit);
      const pnl = order.kind === "closed" && /^[−\d]/.test(amount);
      const direction = pnl ? (amount.startsWith("−") ? "loss" : Number(order.net ?? order.profit) > 0 ? "gain" : undefined) : undefined;
      return <button type="button" className="archive-list-row" key={order.id} aria-haspopup="dialog" onClick={() => select(order)}>
        <span><span className="archive-order-identity"><strong>{order.symbol || "资金流水"}</strong><small>{order.side?.replaceAll("_", " ")}{order.lots != null && ` ${price(order.lots)}`}</small></span>
          <b data-pnl={direction}>{direction === "gain" ? "+" + amount : order.kind === "cash" || order.kind === "closed" ? amount : labels[order.kind]}</b></span>
        <small><span className="archive-order-prices">{order.open_price != null && price(order.open_price)}{order.close_price != null && " → " + price(order.close_price)}</span>
          <time>{(order.ended ?? order.opened)?.slice(0,10)}</time></small>
      </button>;
    })}
    <div className="archive-load-status" ref={sentinel} aria-live="polite" aria-busy={page.loading}>
      {page.loading ? <LoaderCircle className="archive-loading" aria-label="正在加载历史记录" /> : page.error
        ? <Button variant="ghost" disabled={!online} onClick={() => void load(failedCursor.current)}>加载失败，点此重试</Button>
        : page.loaded && page.items.length > 0 && !page.next_cursor ? <small>已显示全部记录</small> : null}
      {page.error && <span className="sr-only" role="alert">{page.error}</span>}
    </div>
    <MobileSheet title={selected?.kind === "cash" ? "资金流水详情" : "历史订单详情"} open={!!selected} close={() => select(undefined)}>
      {selected && <><dl className="mobile-facts">{[["品种",selected.symbol],["订单编号",selected.ticket],["状态",labels[selected.kind]],["入场时间",selected.opened],
        ["结束时间",selected.ended],["入场价",selected.open_price],["出场价",selected.close_price],["所载止损",selected.sl],["所载止盈",selected.tp],
        ["交易盈亏",selected.profit],["佣金",selected.commission],["税费",selected.tax],["隔夜利息",selected.swap],["已实现净盈亏",selected.net],["资金金额",selected.amount],
        ["来源",selected.sources.map(source => sourceLabel[source] || source).join("、")]].filter(([,value]) => value != null).map(([label,value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
        {detailError && <p className="mobile-inline-error" role="alert">{detailError}</p>}
        {selected.kind === "closed" && (selected.chart?.reason ? <p className="trading-empty">{selected.chart.reason}</p> :
          <Button variant="outline" disabled={!online || !selected.chart?.symbol || !selected.open_price || !selected.close_price} onClick={() => {const trade = selected; select(undefined); openChart(trade);}}>查看成交图表</Button>)}</>}
    </MobileSheet>
  </section>;
}
