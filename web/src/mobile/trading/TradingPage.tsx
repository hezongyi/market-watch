import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Badge } from "../components/ui/badge";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "../components/ui/tabs";
import { TabsPanels } from "../components/TabsPanels";
import MobileSheet from "../MobileSheet";
import MobileSelect from "../MobileSelect";
import { useOverlayActive } from "../WatchOverlays";
import TradingOrderSheet from "./TradingOrderSheet";
import TradingPlanSheet from "./TradingPlanSheet";
import { actions, blockerLabels, eventLabels, planPhases, phases, trading, type Account, type Intent, type Order, type Plan, type TradingEvent } from "./trading";
import "./trading.css";
import { money, price } from "./format";

export default function TradingPage({ online, target, stateChanged }: { online: boolean; target?: URLSearchParams; stateChanged(dirty: boolean, busy: boolean): void }) {
  const active = useOverlayActive();
  const eventPageRequest = useRef<AbortController | null>(null);
  const snapshotPageRequest = useRef<AbortController | null>(null);
  const [snapshotPageBusy, setSnapshotPageBusy] = useState(false);
  const eventsAccount = useRef<string | undefined>(undefined);
  const [eventPageBusy, setEventPageBusy] = useState(false);
  const [accounts, setAccounts] = useState<Account[]>([]), [accountId, setAccountId] = useState("");
  const [expanded, setExpanded] = useState(false);
  const [error, setError] = useState(""), [refresh, setRefresh] = useState(0), [readAt, setReadAt] = useState<number>();
  const [tab, setTab] = useState("overview"), [eventCursor, setEventCursor] = useState<string | null>(null), [events, setEvents] = useState<TradingEvent[]>([]);
  const [sheet, setSheet] = useState<{ kind: "order"; order?: Order; action: Intent["action"] } | { kind: "plan"; plan: Plan }>();
  const [sheetOpen, setSheetOpen] = useState(false), [dirty, setDirty] = useState(false), [busy, setBusy] = useState(false);
  const account = accounts.find(a => a.id === accountId) || accounts[0];
  const targetAccount = target?.get("account"), targetPlan = target?.get("plan"), targetCommand = target?.get("command");
  const openedTarget = useRef("");
  useEffect(() => {
    if (!online || !active || !targetAccount || !targetPlan || !accounts.length) return;
    const key = `${targetAccount}:${targetPlan}:${targetCommand || ""}`;
    if (openedTarget.current === key) return;
    if (!accounts.some(a => a.id === targetAccount)) { setError("关联模拟账户不可访问，请检查账户授权。"); return; }
    const controller = new AbortController();
    setAccountId(targetAccount);
    void trading.plan(targetAccount, targetPlan, controller.signal).then(plan => {
      if (controller.signal.aborted) return;
      openedTarget.current = key;
      setTab("plans"); setSheet({ kind: "plan", plan }); setSheetOpen(true);
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => controller.abort();
  }, [online, active, targetAccount, targetPlan, targetCommand, accounts.length]);
  const changed = () => { setExpanded(false); setRefresh(r => r + 1); };
  const reviewingPlanId = sheet?.kind === "plan" ? sheet.plan.id : undefined;
  useEffect(() => {
    if (!online || !sheetOpen || !reviewingPlanId || !account) return;
    const controller = new AbortController();
    void trading.plan(account.id, reviewingPlanId, controller.signal).then(plan => {
      if (controller.signal.aborted) return;
      setSheet(current => current?.kind === "plan" && current.plan.id === plan.id ? { kind: "plan", plan } : current);
      setAccounts(items => items.map(a => a.id === account.id ? { ...a, plans: a.plans.map(p => p.id === plan.id ? plan : p) } : a));
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => controller.abort();
  }, [online, sheetOpen, reviewingPlanId, account?.id, refresh]);
  useEffect(() => {
    if (!online || !active || expanded) return;
    const controller = new AbortController();
    let stopped = false, timer: ReturnType<typeof setTimeout>;
    async function load() {
      if (stopped) return;
      try {
        if (!document.hidden) {
          const result = await trading.accounts(controller.signal);
          if (stopped) return;
          setAccounts(result.items); setReadAt(Date.now()); setError("");
        }
      } catch (e) { if (!stopped) setError(errorMessage(e)); }
      finally { if (!stopped) timer = setTimeout(() => void load(), 3000); }
    }
    void load();
    return () => { stopped = true; clearTimeout(timer); controller.abort(); };
  }, [online, active, refresh, expanded]);
  useEffect(() => {
    eventPageRequest.current?.abort(); setEventPageBusy(false);
    if (eventsAccount.current !== account?.id) {
      eventsAccount.current = account?.id;
      setEvents([]); setEventCursor(null);
    }
    if (!online || !active || !account || tab !== "events") return;
    const controller = new AbortController();
    void trading.events(account.id, controller.signal).then(r => {
      if (!controller.signal.aborted) { setEvents(r.items); setEventCursor(r.next_cursor); }
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => { controller.abort(); eventPageRequest.current?.abort(); };
  }, [online, active, account?.id, tab, refresh]);
  useEffect(() => {
    snapshotPageRequest.current?.abort(); setSnapshotPageBusy(false);
    return () => snapshotPageRequest.current?.abort();
  }, [online, active, account?.id, refresh]);
  async function olderEvents() {
    if (!account || !eventCursor || eventPageBusy || !active || !online) return;
    const controller = new AbortController(); eventPageRequest.current = controller;
    setEventPageBusy(true);
    try {
      const result = await trading.events(account.id, controller.signal, eventCursor);
      if (!controller.signal.aborted) {
        setEvents(old => [...old, ...result.items.filter(e => !old.some(row => row.id === e.id))]);
        setEventCursor(result.next_cursor);
      }
    } catch (e) { if (!controller.signal.aborted) setError(errorMessage(e)); }
    finally { if (!controller.signal.aborted) setEventPageBusy(false); }
  }
  useEffect(() => { if (!sheetOpen) { setDirty(false); setBusy(false); stateChanged(false, false); } }, [sheetOpen]);
  const stale = !readAt || Date.now() - readAt > 15_000;
  const disabled = expanded || !online || stale || Boolean(error) || !account || account.blockers.length > 0;
  async function more(offset: "order_offset" | "history_offset" | "plan_offset", value: number | null | undefined) {
    if (!account || value == null || snapshotPageBusy || !online || !active) return;
    const controller = new AbortController(); snapshotPageRequest.current = controller;
    setSnapshotPageBusy(true);
    try {
      setExpanded(true);
      const next = await trading.state(account.id, offset, value, controller.signal);
      if (controller.signal.aborted) return;
      setAccounts(items => items.map(a => a.id !== account.id ? a : { ...a, page: { ...next.page!,
        next_order_offset: offset === "order_offset" ? next.page!.next_order_offset : a.page!.next_order_offset,
        next_history_offset: offset === "history_offset" ? next.page!.next_history_offset : a.page!.next_history_offset,
        next_plan_offset: offset === "plan_offset" ? next.page!.next_plan_offset : a.page!.next_plan_offset },
        plans: offset === "plan_offset" ? [...a.plans, ...next.plans.filter(p => !a.plans.some(old => old.id === p.id))] : a.plans,
        snapshot: { ...a.snapshot,
          orders: offset === "order_offset" ? [...a.snapshot.orders, ...next.snapshot.orders.filter(o => !a.snapshot.orders.some(old => old.ticket === o.ticket))] : a.snapshot.orders,
          history: offset === "history_offset" ? [...(a.snapshot.history || []), ...(next.snapshot.history || []).filter(o => !(a.snapshot.history || []).some(old => old.ticket === o.ticket && old.broker_time === o.broker_time && old.lots === o.lots && old.status === o.status))] : a.snapshot.history } }));
    } catch (e) { if (!controller.signal.aborted) setError(errorMessage(e)); }
    finally { if (!controller.signal.aborted) setSnapshotPageBusy(false); }
  }
  function open(value: NonNullable<typeof sheet>) { setSheet(value); setSheetOpen(true); }
  return <div className="mobile-trading">
    <p className="more-description">模拟交易 · 指令、计划与后台执行</p>
    {!online && <p role="status">当前离线，仅显示本次页面已读取的状态。交易操作已停用。</p>}
    {expanded && <p role="status">正在浏览分页快照，自动刷新已暂停。刷新状态后可继续交易。</p>}
    {error && <p className="mobile-inline-error" role="alert">{error}</p>}
    {targetCommand && <p className="more-description trading-hash">关联指令：{targetCommand}</p>}
    {!account ? <p role="status">尚未绑定模拟账户。完成独立终端配对后可查看账户和交易草稿。</p> : <>
      {accounts.length > 1 && <MobileSelect label="模拟账户" value={account.id} onChange={setAccountId} items={accounts.map(a => ({ value: a.id, label: `${a.identity.server} ${a.identity.login}` }))} />}
      <div className="trading-account"><Badge variant="outline">模拟 · {account.identity.currency}</Badge><strong>{account.identity.broker} {account.identity.login}</strong></div>
      <p className="more-description">账户金额以 {account.identity.currency} 计；计划风险上限以 USD 计。{account.identity.currency === "CHF" && "风险按券商 USDCHF Bid 换算，汇率过期时停止新增风险。"}</p>
      <p className="more-description">{account.identity.server} · 读取于 {readAt ? new Date(readAt).toLocaleTimeString() : "尚未同步"}</p>
      {account.blockers.length > 0 && <p role="status" className="mobile-inline-error">交易暂不可用：{account.blockers.map(b => blockerLabels[b] || b).join("、")}</p>}
      <Tabs swipe value={tab} onValueChange={v => setTab(String(v))}>
        <TabsList>{[["overview", "概览"], ["plans", "计划"], ["orders", "订单"], ["events", "记录"]].map(([value, label]) => <TabsTrigger value={value} key={value}>{label}</TabsTrigger>)}</TabsList>
        <TabsPanels>
        <TabsContent value="overview">
          <dl className="mobile-facts">
            {[[`余额 ${account.identity.currency}`, money(account.snapshot.balance)], [`权益 ${account.identity.currency}`, money(account.snapshot.equity)], [`可用保证金 ${account.identity.currency}`, money(account.snapshot.free_margin)],
              ["EA", account.snapshot.ea_online ? "在线" : "离线"], ["券商", account.snapshot.broker_online ? "在线" : "离线"],
              ["终端交易许可", account.snapshot.trading_allowed ? "已开启" : "已关闭"]].map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value || "尚未同步"}</dd></div>)}
          </dl>
          {account.identity.currency === "CHF" && <p className="more-description">USDCHF 换算报价：{account.snapshot.usd_chf_quote ? `Bid ${price(account.snapshot.usd_chf_quote.bid)} / Ask ${price(account.snapshot.usd_chf_quote.ask)} · ${account.snapshot.usd_chf_quote.observed_at ? new Date(account.snapshot.usd_chf_quote.observed_at).toLocaleString() : "等待新报价"}` : "尚未同步"}</p>}
          {Object.entries(account.snapshot.quotes || {}).map(([symbol, q]) => <section className="trading-step" key={symbol}><strong>{symbol}</strong><p>Bid {price(q.bid)} / Ask {price(q.ask)}</p><small>报价时间 {q.observed_at ? new Date(q.observed_at).toLocaleString() : "等待新报价"}</small></section>)}
          <p className="more-description">分析来源与券商执行报价分别保存。Windows / EA 离线时，动态条件与管理暂停；已有券商挂单和 SL/TP 仍由券商处理。</p>
        </TabsContent>
        <TabsContent value="plans">
          {!account.plans.length && <p>暂无计划。助手草稿和手机交易意图会在这里出现。</p>}
          {account.plans.map(p => <Button variant="outline" className="trading-plan-row" key={p.id} onClick={() => open({ kind: "plan", plan: p })}><span>{p.spec.title}<small>版本 {p.version} · 批准 {p.approved_version || "待确认"} · {planPhases[p.state] || p.state}</small></span></Button>)}
          {account.page?.next_plan_offset != null && <Button variant="outline" disabled={snapshotPageBusy || !online} onClick={() => void more("plan_offset", account.page?.next_plan_offset)}>更多计划</Button>}
        </TabsContent>
        <TabsContent value="orders">
          <Button disabled={disabled} onClick={() => open({ kind: "order", action: "open" })}>新建模拟交易</Button>
          {[["position", "持仓"], ["pending", "挂单"]].map(([status, label]) => <section key={status}><h3>{label}</h3>
            {!account.snapshot.orders.some(o => o.status === status) && <p>暂无{label}</p>}
            {account.snapshot.orders.filter(o => o.status === status).map(o => <section className="trading-step" key={o.ticket}>
              <strong>{o.symbol} · {o.order_type} · {o.lots} 手</strong><p>订单 {o.ticket}</p><p>SL {o.sl} / TP {o.tp}</p>
              <div className="trading-actions"><Button variant="outline" disabled={disabled} onClick={() => open({ kind: "order", action: "modify", order: o })}>修改</Button>
                <Button variant="outline" disabled={disabled} onClick={() => open({ kind: "order", action: status === "pending" ? "cancel" : "close", order: o })}>{status === "pending" ? "撤单" : "全平 / 部分平仓"}</Button></div>
            </section>)}
          </section>)}
          {account.page?.next_order_offset != null && <Button variant="outline" disabled={snapshotPageBusy || !online} onClick={() => void more("order_offset", account.page?.next_order_offset)}>更多订单</Button>}
          <h3>指令结果</h3>{account.plans.flatMap(p => p.commands).map(c => <section className="trading-step" key={c.id}><strong>{phases[c.state] || c.state}</strong><p>{actions[c.payload.action]} · {c.payload.symbol}</p><small className="trading-hash">{c.id}</small></section>)}
        </TabsContent>
        <TabsContent value="events">
          <Button variant="outline" disabled={!events.length} onClick={() => {
            const url = URL.createObjectURL(new Blob([JSON.stringify({ exported_at: new Date().toISOString(), account: account.identity, scope: "当前已读取分页", events, history: account.snapshot.history || [] }, null, 2)], { type: "application/json" }));
            const link = document.createElement("a"); link.href = url; link.download = "trading-events.json"; link.click(); URL.revokeObjectURL(url);
          }}>导出当前记录</Button>
          <p className="more-description">券商历史{account.snapshot.history_truncated ? "可能截断，仅覆盖终端已加载部分" : "按终端报告范围读取"}。原生券商时间不代表已核验 UTC。</p>
          <h3>券商可读历史</h3>
          {(account.snapshot.history || []).map((o, i) => <section className="trading-step" key={`${o.ticket}-${i}`}><strong>{o.symbol} · {o.order_type} · {o.lots} 手</strong><p>订单 {o.ticket} · {o.status}</p><p>价格 {price(o.open_price)} · SL {price(o.sl)} / TP {price(o.tp)}</p><p>佣金 {o.commission == null ? "未知" : money(o.commission)} · 隔夜费 {o.swap == null ? "未知" : money(o.swap)} · 盈亏 {o.profit == null ? "未知" : money(o.profit)} {account.identity.currency}</p><small>券商原生时间 {o.broker_time || "未知"}</small></section>)}
          {account.page?.next_history_offset != null && <Button variant="outline" disabled={snapshotPageBusy || !online} onClick={() => void more("history_offset", account.page?.next_history_offset)}>更多券商历史</Button>}
          <h3>交易事件</h3>
          {!events.length && <p>暂无交易事件</p>}{events.map(e => <section className="trading-step" key={e.id}><strong>{eventLabels[e.kind] || e.kind}</strong><p>{new Date(e.observed_at).toLocaleString()}</p><p>{String(e.payload.reason || (e.payload.result as Record<string, unknown> | undefined)?.reason || "")}</p><small className="trading-hash">{e.command_id || e.plan_id || e.id}</small></section>)}
          {eventCursor && <Button variant="outline" disabled={!online || eventPageBusy} onClick={() => void olderEvents()}>更早记录</Button>}
        </TabsContent>
        </TabsPanels>
      </Tabs>
    </>}
    <Button variant="ghost" disabled={!online} onClick={changed}>刷新状态</Button>
    <MobileSheet title={sheet?.kind === "plan" ? "审阅交易计划" : "审阅模拟交易"} open={sheetOpen} dirty={dirty} dismissible={!busy} close={() => setSheetOpen(false)} onClosed={() => setSheet(undefined)}>
      {account && sheet?.kind === "order" && <TradingOrderSheet key={`${sheet.action}-${sheet.order?.ticket || "new"}`} account={account} online={!disabled} order={sheet.order} action={sheet.action} changed={changed} stateChanged={(d, b) => { setDirty(d); setBusy(b); stateChanged(d, b); }} />}
      {account && sheet?.kind === "plan" && <TradingPlanSheet accountId={account.id} plan={account.plans.find(p => p.id === sheet.plan.id) || sheet.plan} disabled={disabled} changed={changed} busyChanged={b => { setBusy(b); stateChanged(false, b); }} />}
    </MobileSheet>
  </div>;
}
