import { useEffect, useRef, useState } from "react";
import { errorMessage } from "../../api";
import { readSnapshot, writeSnapshot } from "../cache";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { RadioGroup, RadioGroupItem } from "../components/ui/radio-group";
import { Switch } from "../components/ui/switch";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "../components/ui/tabs";
import { TabsPanels } from "../components/TabsPanels";
import MobileSheet from "../MobileSheet";
import { MobileOverlaysProvider } from "../WatchOverlays";
import { ChevronDown, ChevronRight, CircleCheck, CircleAlert, CirclePause, Plus, Download } from "lucide-react";
import PagePullRefresh from "../PagePullRefresh";
import TradingDisclosure from "./TradingDisclosure";
import { HeaderIconButton } from "../components/HeaderIconButton";
import TradingOverview from "./TradingOverview";
import { displayTime } from "../displayTime";
import TradingOrderSheet from "./TradingOrderSheet";
import TradingPlanSheet from "./TradingPlanSheet";
import { accountMode, actions, blockerLabels, eventLabels, planPhases, phases, trading, type Account, type Intent, type Order, type Plan, type TradingEvent, type TradingSession } from "./trading";
import { TradingOrderFacts, TradingOrderList } from "./TradingOrderList";

const accountPreference = "trading-account-selection";

const channelStates = {
  ready: { icon: CircleCheck, label: "交易通道就绪" },
  closed: { icon: CirclePause, label: "账户交易已关闭" },
  blocked: { icon: CircleAlert, label: "交易暂不可用" },
} as const;
type ChannelState = keyof typeof channelStates;

function accountStatus(account: Account | undefined, unavailable: boolean) {
  const enabled = account?.enabled ?? !account?.blockers.includes("ACCOUNT_DISABLED");
  const blockers = account?.blockers.filter(b => enabled || !["ACCOUNT_DISABLED", "TRADING_ALLOWED"].includes(b)) ?? [];
  const channel: ChannelState = !account || unavailable || blockers.length ? "blocked" : enabled ? "ready" : "closed";
  return { channel, enabled, blockers };
}

function AccountIdentity({ account, channel, trigger = false }: { account: Account; channel?: ChannelState; trigger?: boolean }) {
  const indicator = channel && channelStates[channel];
  return <span className="trading-account-name">
    <span className="trading-account-broker">{account.identity.broker}{trigger && <ChevronDown aria-hidden="true" />}</span>
    <span className="trading-account-details">
      <span className="trading-account-login">{account.display_login ?? account.identity.login}</span>
      <span className="trading-account-tags">
        <Badge variant="outline" data-mode={account.identity.environment}>MT4 {accountMode(account)}</Badge>
        <Badge variant="outline">{account.identity.currency}</Badge>
        {indicator && <span className="trading-channel" data-state={channel} title={indicator.label}>
          <indicator.icon aria-hidden="true" />
        </span>}
      </span>
    </span>
  </span>;
}

export default function TradingPage({ online, target, session }: { online: boolean; target: URLSearchParams; session: TradingSession }) {
  const surface = useRef<HTMLDivElement>(null);
  const [pulling, setPulling] = useState(false);
  const [verifiedRead, setVerifiedRead] = useState(false);
  const eventPageRequest = useRef<AbortController | null>(null);
  const snapshotPageRequest = useRef<AbortController | null>(null);
  const [snapshotPageBusy, setSnapshotPageBusy] = useState(false);
  const eventsAccount = useRef<string | undefined>(undefined);
  const [eventPageBusy, setEventPageBusy] = useState(false);
  const [accounts, setAccounts] = useState<Account[]>(session.accounts), [accountId, setAccountId] = useState(session.selected);
  const [expanded, setExpanded] = useState(false);
  const [error, setError] = useState(""), [refresh, setRefresh] = useState(0), [readAt, setReadAt] = useState(session.readAt);
  const [tab, setTab] = useState("overview"), [eventCursor, setEventCursor] = useState<string | null>(null), [events, setEvents] = useState<TradingEvent[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [sheet, setSheet] = useState<{ kind: "order"; order?: Order; action: Intent["action"] } | { kind: "plan"; plan: Plan } | { kind: "detail"; order: Order }>();
  const [sheetOpen, setSheetOpen] = useState(false), [dirty, setDirty] = useState(false), [busy, setBusy] = useState(false);
  const account = accounts.find(a => a.id === accountId);
  const [accountsOpen, setAccountsOpen] = useState(false);
  const [switchRequest, setSwitchRequest] = useState<{ accountId: string; enabled: boolean; key: string }>();
  const [switchBusy, setSwitchBusy] = useState(false), [switchError, setSwitchError] = useState("");
  const switchAccount = accounts.find(a => a.id === switchRequest?.accountId);
  function closeAccounts() {
    setAccountsOpen(false);
    setSwitchRequest(undefined);
    setSwitchError("");
  }
  const sheetAccountId = useRef("");
  const targetRequest = useRef<AbortController | null>(null);
  const activeAccount = useRef("");
  activeAccount.current = accountId;
  function selectAccount(id: string, freshSnapshot = false) {
    if (id !== activeAccount.current && !freshSnapshot) {
      setVerifiedRead(false);
      setRefresh(value => value + 1);
    }
    targetRequest.current?.abort();
    activeAccount.current = id; session.selected = id;
    setAccountId(id); setSheetOpen(false); setSheet(undefined); closeAccounts();
    setHistoryOpen(false); setTab("overview"); setEvents([]); setEventCursor(null); setExpanded(false); setError("");
  }
  useEffect(() => { if (surface.current) surface.current.scrollTop = 0; }, [accountId, tab]);
  const targetAccount = target.get("account"), targetPlan = target.get("plan"), targetCommand = target.get("command");
  const openedTarget = useRef("");
  useEffect(() => {
    if (!online || !targetAccount || !targetPlan || !accounts.length || busy || dirty || accountsOpen || sheetOpen) return;
    const key = `${targetAccount}:${targetPlan}:${targetCommand || ""}`;
    if (openedTarget.current === key) return;
    if (!accounts.some(a => a.id === targetAccount)) { setError("关联交易账户不可访问，请检查账户授权。"); return; }
    const controller = new AbortController();
    selectAccount(targetAccount); targetRequest.current = controller;
    void trading.plan(targetAccount, targetPlan, controller.signal).then(plan => {
      if (controller.signal.aborted || activeAccount.current !== targetAccount) return;
      openedTarget.current = key; sheetAccountId.current = targetAccount;
      setTab("plans"); setSheet({ kind: "plan", plan }); setSheetOpen(true);
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => controller.abort();
  }, [online, targetAccount, targetPlan, targetCommand, accounts.length, busy, dirty, sheetOpen, accountsOpen]);
  const changed = () => { setExpanded(false); setRefresh(r => r + 1); };
  const reviewingPlanId = sheet?.kind === "plan" ? sheet.plan.id : undefined;
  useEffect(() => {
    if (!online || !sheetOpen || !reviewingPlanId || !account) return;
    const controller = new AbortController();
    void trading.plan(account.id, reviewingPlanId, controller.signal).then(plan => {
      if (controller.signal.aborted) return;
      setSheet(current => current?.kind === "plan" && current.plan.id === plan.id ? { kind: "plan", plan } : current);
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => controller.abort();
  }, [online, sheetOpen, reviewingPlanId, account?.id, refresh, readAt]);
  useEffect(() => {
    if (!online || expanded) { setPulling(false); return; }
    const controller = new AbortController();
    let stopped = false, timer: ReturnType<typeof setTimeout>;
    async function load() {
      if (stopped) return;
      try {
        if (!document.hidden) {
          const result = await trading.accounts(controller.signal);
          const preference = !stopped && !activeAccount.current && result.items.length && session.profile
            ? await readSnapshot<string>(session.profile, accountPreference).catch(() => undefined)
            : undefined;
          if (stopped) return;
          if (!result.items.some(a => a.id === activeAccount.current)) {
            const preferred = result.items.find(a => a.id === preference?.value);
            const fallback = result.items.find(a => a.identity.environment === "demo") ?? result.items[0];
            selectAccount((preferred ?? fallback)?.id ?? "", true);
          }
          result.items.forEach(a => session.rememberEquity(a));
          session.accounts = result.items; session.readAt = Date.now();
          setAccounts(result.items); setReadAt(session.readAt); setVerifiedRead(true); setError("");
        }
      } catch (e) { if (!stopped) setError(errorMessage(e)); }
      finally { if (!stopped) { setPulling(false); timer = setTimeout(() => void load(), 3000); } }
    }
    void load();
    return () => { stopped = true; clearTimeout(timer); controller.abort(); };
  }, [online, refresh, expanded, session]);
  useEffect(() => {
    eventPageRequest.current?.abort(); setEventPageBusy(false);
    if (eventsAccount.current !== account?.id) {
      eventsAccount.current = account?.id;
      const previous = account && session.events.get(account.id);
      setEvents(previous?.items ?? []); setEventCursor(previous?.next_cursor ?? null);
    }
    if (!online || !account || tab !== "events") return;
    const controller = new AbortController();
    void trading.events(account.id, controller.signal).then(r => {
      if (!controller.signal.aborted) { session.events.set(account.id, r); setEvents(r.items); setEventCursor(r.next_cursor); }
    }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => { controller.abort(); eventPageRequest.current?.abort(); };
  }, [online, account?.id, tab, refresh, session]);
  useEffect(() => {
    snapshotPageRequest.current?.abort(); setSnapshotPageBusy(false);
    return () => snapshotPageRequest.current?.abort();
  }, [online, account?.id, refresh]);
  async function olderEvents() {
    if (!account || !eventCursor || eventPageBusy || !online) return;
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
  useEffect(() => { if (!sheetOpen) { setDirty(false); setBusy(false); } }, [sheetOpen]);
  const [expiredRead, setExpiredRead] = useState<number>();
  useEffect(() => {
    if (!readAt) return;
    const timer = setTimeout(() => setExpiredRead(readAt), Math.max(0, readAt + 15_000 - Date.now()));
    return () => clearTimeout(timer);
  }, [readAt]);
  const stale = pulling || !verifiedRead || !readAt || expiredRead === readAt || Date.now() - readAt >= 15_000;
  const unavailable = !online || stale || expanded || Boolean(error);
  const { channel, blockers: optionalBlockers } = accountStatus(account, unavailable);
  const disabled = !account || channel !== "ready";
  async function more(offset: "order_offset" | "history_offset" | "plan_offset", value: number | null | undefined) {
    if (!account || value == null || snapshotPageBusy || !online) return;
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
  function open(value: NonNullable<typeof sheet>) { sheetAccountId.current = account?.id || ""; setSheet(value); setSheetOpen(true); }
  const detailOrder = sheet?.kind === "detail" ? sheet.order : undefined;
  const historical = detailOrder?.status === "closed" || detailOrder?.status === "cancelled";
  const currentOrder = !historical && detailOrder ? account?.snapshot.orders.find(o =>
    o.ticket === detailOrder.ticket && o.status === detailOrder.status) : undefined;
  let sheetTitle = "审阅交易计划";
  if (detailOrder) sheetTitle = historical ? "历史订单详情" : "订单详情";
  if (sheet?.kind === "order") sheetTitle = sheet.action === "open" ? "新建交易计划" : actions[sheet.action];
  const canDraft = !!account && !expanded && online && !stale && !error && account.blockers.every(b => ["ACCOUNT_DISABLED", "TRADING_ALLOWED"].includes(b));
  const archivedPlans = account?.plans.filter(p => p.state === "archived") || [];
  function planRow(p: Plan) {
    return <Button variant="ghost" className="trading-plan-row" key={p.id} onClick={() => open({ kind: "plan", plan: p })}>
      <span><strong>{p.spec.title}</strong><small>{planPhases[p.state] || p.state} · v{p.version}{p.approved_version && p.approved_version !== p.version ? ` · 仍按 v${p.approved_version} 管理` : ""}</small></span>
      <ChevronRight aria-hidden="true" />
    </Button>;
  }
  return <section className="mobile-content mobile-controls mobile-trading trading-page" aria-label="交易">
    <MobileOverlaysProvider>
    <header className="mobile-title">
      <Button variant="plain" className="mobile-group-button trading-account-trigger" aria-label={account ? `选择交易账户，当前为${accountMode(account)} ${account.identity.currency}，${account.identity.broker} ${account.display_login ?? account.identity.login}，${channelStates[channel].label}` : "选择交易账户"}
        aria-haspopup="dialog" aria-expanded={accountsOpen} disabled={!account} onClick={() => setAccountsOpen(true)}>
        {account ? <AccountIdentity account={account} channel={channel} trigger /> : "交易账户"}
      </Button>
      <div className="mobile-header-actions">
        <HeaderIconButton icon={Plus} label="新建交易计划" aria-haspopup="dialog" aria-expanded={sheetOpen && sheet?.kind === "order" && sheet.action === "open"}
          disabled={!canDraft} onClick={() => open({ kind: "order", action: "open" })} />
      </div>
    </header>
      <Tabs swipe value={tab} onValueChange={v => setTab(String(v))}>
        {account && <div className="mobile-page-tabs-nav"><TabsList variant="line" aria-label="交易视图">{[["overview", "概览"], ["plans", "计划"], ["orders", "订单"], ["events", "记录"]].map(([value, label]) => <TabsTrigger value={value} key={value}>{label}</TabsTrigger>)}</TabsList></div>}
        <div className="trading-panel-scroll" ref={surface}>
    <PagePullRefresh surface={surface} enabled={online && !sheetOpen && !accountsOpen && !busy && !snapshotPageBusy}
      scope={accountId + tab} refreshing={pulling} refresh={() => {setPulling(true); changed();}} />
    {!online && <p className="trading-notice" role="status">当前离线，仅显示本次页面已读取的状态。交易操作已停用。</p>}
    {expanded && <p className="trading-notice" role="status">正在浏览分页快照，自动刷新已暂停。下拉刷新后可继续交易。</p>}
    {error && <p className="mobile-inline-error" role="alert">{error}</p>}
    {targetCommand && targetAccount === account?.id && <p className="trading-hash">关联指令：{targetCommand}</p>}
    {!account ? <p className="trading-empty" role="status">{readAt ? "当前账户不可用。请核对账户授权。" : !online ? "尚无可显示的账户快照" : error ? "未能读取账户，请刷新重试" : ""}</p> : <>
      {optionalBlockers.length > 0 && <div role="status" className="trading-notice"><CirclePause aria-hidden="true" /><div><strong>交易暂不可用</strong><p>{optionalBlockers.map(b => blockerLabels[b] || b).join("、")}</p></div></div>}
        <TabsPanels>
        <TabsContent value="overview">
          <TradingOverview session={session} key={account.id} account={account} online={online} unavailable={unavailable} active={tab === "overview"} refresh={refresh} changed={changed} />
        </TabsContent>
        <TabsContent value="plans">
          {!account.plans.length && <p className="trading-empty">暂无计划。助手草稿和手机交易意图会在这里出现。</p>}
          {account.plans.filter(p => p.state !== "archived").map(planRow)}
          {archivedPlans.length > 0 && <TradingDisclosure title="已归档计划" meta={`${archivedPlans.length} 份已读取`}>
            {archivedPlans.map(planRow)}
          </TradingDisclosure>}
          {account.page?.next_plan_offset != null && <Button variant="outline" disabled={snapshotPageBusy || !online} onClick={() => void more("plan_offset", account.page?.next_plan_offset)}>更多计划</Button>}
        </TabsContent>
        <TabsContent value="orders" className="trading-orders-panel">
          {!account.snapshot.orders.length && <p className="trading-empty">{account.snapshot.complete ? "本次快照没有持仓或挂单" : "尚无完整的订单快照"}</p>}
          {[["position", "持仓"], ["pending", "挂单"]].map(([status, label]) => {
            const orders = account.snapshot.orders.filter(o => o.status === status);
            if (!orders.length) return null;
            return <section key={status}><h3 className="trading-order-heading"><span>{label} <span className="order-count">{orders.length}{account.page?.next_order_offset != null && "+"}</span></span><small>{status === "position" ? "浮动盈亏" : "挂单价"}</small></h3>
              <TradingOrderList orders={orders} snapshot={account.snapshot} onSelect={order => open({kind: "detail", order})} />
            </section>;
          })}
          {account.page?.next_order_offset != null && <Button variant="outline" disabled={snapshotPageBusy || !online} onClick={() => void more("order_offset", account.page?.next_order_offset)}>更多订单</Button>}
          {account.plans.some(p => p.commands.length > 0) && <><h3>指令结果</h3>{account.plans.flatMap(p => p.commands).map(c =>
            <TradingDisclosure key={c.id} title={phases[c.state] || c.state} meta={`${actions[c.payload.action]} · ${c.payload.symbol}`}>
              <p className="trading-hash">指令编号 {c.id}</p>
            </TradingDisclosure>)}</>}
        </TabsContent>
        <TabsContent value="events">
          <details className="trading-history" open={historyOpen}>
            <summary onClick={e => { e.preventDefault(); setHistoryOpen(v => !v); }}>券商历史<ChevronRight aria-hidden="true" /></summary>
          <p className="more-description">券商历史{account.snapshot.history_truncated ? "可能截断，仅覆盖终端已加载部分" : "按终端报告范围读取"}。原生券商时间不代表已核验 UTC。</p>
          {!account.snapshot.history?.length && <p className="trading-empty">暂无券商历史</p>}
          {!!account.snapshot.history?.length && <><h3 className="trading-order-heading">历史订单<small>已实现净盈亏 · {account.identity.currency}</small></h3>
            <TradingOrderList orders={account.snapshot.history} snapshot={account.snapshot} onSelect={order => open({kind: "detail", order})} /></>}
          {account.page?.next_history_offset != null && <Button variant="outline" disabled={snapshotPageBusy || !online} onClick={() => void more("history_offset", account.page?.next_history_offset)}>更多券商历史</Button>}
          </details>
          <div className="trading-section-title"><h3>交易事件</h3><Button variant="ghost" aria-label="导出当前记录" disabled={!events.length && !account.snapshot.history?.length} onClick={() => {
            const url = URL.createObjectURL(new Blob([JSON.stringify({ exported_at: new Date().toISOString(), account: account.identity, scope: "当前已读取分页", events, history: account.snapshot.history || [] }, null, 2)], { type: "application/json" }));
            const link = document.createElement("a"); link.href = url; link.download = "trading-events.json"; link.click(); URL.revokeObjectURL(url);
          }}><Download data-icon="inline-start" aria-hidden="true" />导出</Button></div>
          {!events.length && <p className="trading-empty">暂无交易事件</p>}{events.map(e => <article className="trading-event" key={e.id}>
            <TradingDisclosure title={eventLabels[e.kind] || e.kind} meta={displayTime(e.observed_at, true)}>
              <p className="trading-hash">关联编号 {e.command_id || e.plan_id || e.id}</p>
            </TradingDisclosure>
            {Boolean(e.payload.reason || (e.payload.result as Record<string, unknown> | undefined)?.reason) && <p>{String(e.payload.reason || (e.payload.result as Record<string, unknown> | undefined)?.reason)}</p>}
          </article>)}
          {eventCursor && <Button variant="outline" disabled={!online || eventPageBusy} onClick={() => void olderEvents()}>更早记录</Button>}
        </TabsContent>
        </TabsPanels>
        </>}
        </div>
      </Tabs>
    <MobileSheet title={sheetTitle} open={sheetOpen && !!account && sheetAccountId.current === account.id} dirty={dirty} dismissible={!busy} close={() => setSheetOpen(false)} onClosed={() => setSheet(undefined)}>
      {account && account.id === sheetAccountId.current && detailOrder && <>
        <TradingOrderFacts order={currentOrder ?? detailOrder} currency={account.identity.currency} lotStep={account.snapshot.instruments?.find(i => i.symbol === detailOrder.symbol)?.lot_step} />
        {!historical && (currentOrder ? <div className="trading-detail-actions">
          <Button variant="outline" disabled={disabled} onClick={() => open({kind:"order", order:currentOrder, action:"modify"})}>修改</Button>
          <Button variant="outline" disabled={disabled} onClick={() => open({kind:"order", order:currentOrder, action:currentOrder.status === "pending" ? "cancel" : "close"})}>{currentOrder.status === "pending" ? "撤单" : "平仓"}</Button>
        </div> : <p role="status">此订单已不在当前快照中。</p>)}
      </>}
      {account && account.id === sheetAccountId.current && sheet?.kind === "order" && <TradingOrderSheet key={`${sheet.action}-${sheet.order?.ticket || "new"}`} account={account} online={canDraft} executable={!disabled} order={sheet.order} action={sheet.action} changed={changed} stateChanged={(d, b) => { setDirty(d); setBusy(b); }} />}
      {account && account.id === sheetAccountId.current && sheet?.kind === "plan" && <TradingPlanSheet key={`${account.id}-${sheet.plan.id}`} accountLabel={`${accountMode(account)} · ${account.identity.login}`} accountId={account.id} plan={sheet.plan} disabled={disabled} changed={changed} busyChanged={setBusy} />}
    </MobileSheet>
    <MobileSheet title={switchAccount && switchRequest ? (switchRequest.enabled ? "启用账户交易" : "关闭账户交易") : "交易账户"}
      description={switchRequest ? undefined : `当前账户 · ${channelStates[channel].label}`}
      open={accountsOpen && !!account} dismissible={!switchBusy} close={closeAccounts}>
      {switchAccount && switchRequest ? <div className="mobile-trading">
        <AccountIdentity account={switchAccount} />
        <p>{switchRequest.enabled ? "开启后，可执行此账户已批准的计划。草稿仍需批准，已停止的计划需手动恢复。"
          : "关闭后将停止计划管理和未发送的指令。已发送的指令仍可能成交，券商已有持仓、挂单和止损止盈继续有效。"}</p>
        {switchError && <p role="alert">{switchError}</p>}
        <div className="trading-form-actions">
          <Button variant="outline" disabled={switchBusy} onClick={() => setSwitchRequest(undefined)}>取消</Button>
          <Button disabled={switchBusy || !online || stale || expanded} onClick={async () => {
            if (switchBusy) return;
            setSwitchBusy(true); setSwitchError("");
            try {
              const saved = await trading.execution(switchAccount, switchRequest.enabled, switchRequest.key);
              setAccounts(items => items.map(a => a.id === saved.id ? { ...a, enabled: saved.enabled } : a));
              setSwitchRequest(undefined); changed();
            } catch (e) { setSwitchError(errorMessage(e)); }
            finally { setSwitchBusy(false); }
          }}>{switchBusy ? "处理中…" : `确认${switchRequest.enabled ? "启用" : "关闭"}${accountMode(switchAccount)}交易`}</Button>
        </div>
      </div> : <RadioGroup value={accountId} aria-label="选择交易账户" className="watch-group-list trading-account-list"
        onValueChange={value => {
          const id = String(value);
          selectAccount(id);
          if (session.profile) void writeSnapshot(session.profile, accountPreference, id).catch(() => {});
        }}>
        {accounts.map(a => {
          const { channel: rowChannel } = accountStatus(a, unavailable);
          return <div className="trading-account-choice" key={a.id}>
            <RadioGroupItem value={a.id} variant="row" aria-label={`${accountMode(a)} ${a.identity.currency} ${a.identity.broker} ${a.display_login ?? a.identity.login}，${channelStates[rowChannel].label}`}
              onClick={() => { if (a.id === accountId) closeAccounts(); }}>
              <AccountIdentity account={a} channel={rowChannel} />
            </RadioGroupItem>
            {typeof a.enabled === "boolean" && <label className="trading-account-permission">
              <Switch size="lg" checked={a.enabled} disabled={!online || stale || expanded || switchBusy}
                aria-label={`${accountMode(a)} ${a.identity.currency} ${a.display_login ?? a.identity.login} 交易许可`}
                onCheckedChange={next => {
                  setSwitchError(""); setSwitchRequest({ accountId: a.id, enabled: next, key: crypto.randomUUID() });
                }} />
              <small>{a.enabled ? "交易已开" : "交易已关"}</small>
            </label>}
          </div>;
        })}
      </RadioGroup>}
    </MobileSheet>
    </MobileOverlaysProvider>
  </section>;
}
