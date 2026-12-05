import { useEffect, useState } from "react";
import { errorMessage } from "../../api";
import { Button } from "../components/ui/button";
import { Badge } from "../components/ui/badge";
import { Tabs, TabsList, TabsTrigger, TabsContent } from "../components/ui/tabs";
import MobileSheet from "../MobileSheet";
import MobileSelect from "../MobileSelect";
import { useOverlayActive } from "../WatchOverlays";
import TradingOrderSheet from "./TradingOrderSheet";
import TradingPlanSheet from "./TradingPlanSheet";
import { actions, phases, trading, type Account, type Intent, type Order, type Plan, type TradingEvent } from "./trading";
import "./trading.css";

export default function TradingPage({ online, stateChanged }: { online: boolean; stateChanged(dirty: boolean, busy: boolean): void }) {
  const active = useOverlayActive();
  const [accounts, setAccounts] = useState<Account[]>([]), [accountId, setAccountId] = useState("");
  const [error, setError] = useState(""), [refresh, setRefresh] = useState(0), [readAt, setReadAt] = useState<number>();
  const [tab, setTab] = useState("overview"), [events, setEvents] = useState<TradingEvent[]>([]);
  const [sheet, setSheet] = useState<{ kind: "order"; order?: Order; action: Intent["action"] } | { kind: "plan"; plan: Plan }>();
  const [sheetOpen, setSheetOpen] = useState(false), [dirty, setDirty] = useState(false), [busy, setBusy] = useState(false);
  const account = accounts.find(a => a.id === accountId) || accounts[0];
  const changed = () => setRefresh(r => r + 1);
  useEffect(() => {
    if (!online || !active) return;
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
  }, [online, active, refresh]);
  useEffect(() => {
    if (!online || !active || !account || tab !== "events") return;
    const controller = new AbortController();
    void trading.events(account.id, controller.signal).then(r => { if (!controller.signal.aborted) setEvents(r.items); }).catch(e => { if (!controller.signal.aborted) setError(errorMessage(e)); });
    return () => controller.abort();
  }, [online, active, account?.id, tab, refresh]);
  useEffect(() => { if (!sheetOpen) { setDirty(false); setBusy(false); stateChanged(false, false); } }, [sheetOpen]);
  const stale = !readAt || Date.now() - readAt > 15_000;
  const disabled = !online || stale || Boolean(error) || !account || account.blockers.length > 0;
  function open(value: NonNullable<typeof sheet>) { setSheet(value); setSheetOpen(true); }
  return <div className="mobile-trading">
    <p className="more-description">模拟交易 · 指令、计划与后台执行</p>
    {!online && <p role="status">当前离线，仅显示本次页面已读取的状态。交易操作已停用。</p>}
    {error && <p className="mobile-inline-error" role="alert">{error}</p>}
    {!account ? <p role="status">尚未绑定模拟账户。完成独立终端配对后可查看账户和交易草稿。</p> : <>
      {accounts.length > 1 && <MobileSelect label="模拟账户" value={account.id} onChange={setAccountId} items={accounts.map(a => ({ value: a.id, label: `${a.identity.server} ${a.identity.login}` }))} />}
      <div className="trading-account"><Badge variant="outline">模拟 · {account.identity.currency}</Badge><strong>{account.identity.broker} {account.identity.login}</strong></div>
      <p className="more-description">{account.identity.server} · 读取于 {readAt ? new Date(readAt).toLocaleTimeString() : "尚未同步"}</p>
      {account.blockers.length > 0 && <p role="status" className="mobile-inline-error">交易暂不可用：{account.blockers.join("、")}</p>}
      <Tabs value={tab} onValueChange={v => setTab(String(v))}>
        <TabsList>{[["overview", "概览"], ["plans", "计划"], ["orders", "订单"], ["events", "记录"]].map(([value, label]) => <TabsTrigger value={value} key={value}>{label}</TabsTrigger>)}</TabsList>
        <TabsContent value="overview">
          <dl className="mobile-facts">
            {[["余额", account.snapshot.balance], ["权益", account.snapshot.equity], ["可用保证金", account.snapshot.free_margin],
              ["EA", account.snapshot.ea_online ? "在线" : "离线"], ["券商", account.snapshot.broker_online ? "在线" : "离线"],
              ["终端交易许可", account.snapshot.trading_allowed ? "已开启" : "已关闭"]].map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value || "尚未同步"}</dd></div>)}
          </dl>
          {Object.entries(account.snapshot.quotes || {}).map(([symbol, q]) => <section className="trading-step" key={symbol}><strong>{symbol}</strong><p>Bid {q.bid} / Ask {q.ask}</p><small>报价时间 {new Date(q.observed_at).toLocaleString()}</small></section>)}
          <p className="more-description">分析来源与券商执行报价分别保存。Windows / EA 离线时，动态条件与管理暂停；已有券商挂单和 SL/TP 仍由券商处理。</p>
        </TabsContent>
        <TabsContent value="plans">
          {!account.plans.length && <p>暂无计划。助手草稿和手机交易意图会在这里出现。</p>}
          {account.plans.map(p => <Button variant="outline" className="trading-plan-row" key={p.id} onClick={() => open({ kind: "plan", plan: p })}><span>{p.spec.title}<small>版本 {p.version} · 批准 {p.approved_version || "待确认"} · {p.state}</small></span></Button>)}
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
          <h3>指令结果</h3>{account.plans.flatMap(p => p.commands).map(c => <section className="trading-step" key={c.id}><strong>{phases[c.state] || c.state}</strong><p>{actions[c.payload.action]} · {c.payload.symbol}</p><small className="trading-hash">{c.id}</small></section>)}
        </TabsContent>
        <TabsContent value="events">
          <Button variant="outline" disabled={!events.length} onClick={() => {
            const url = URL.createObjectURL(new Blob([JSON.stringify(events, null, 2)], { type: "application/json" }));
            const link = document.createElement("a"); link.href = url; link.download = "trading-events.json"; link.click(); URL.revokeObjectURL(url);
          }}>导出当前记录</Button>
          <p className="more-description">券商历史{account.snapshot.history_truncated ? "可能截断，仅覆盖终端已加载部分" : "按终端报告范围读取"}。原生券商时间不代表已核验 UTC。</p>
          {!events.length && <p>暂无交易事件</p>}{events.map(e => <section className="trading-step" key={e.id}><strong>{e.kind}</strong><p>{new Date(e.observed_at).toLocaleString()}</p><small className="trading-hash">{e.command_id || e.plan_id || e.id}</small></section>)}
        </TabsContent>
      </Tabs>
    </>}
    <Button variant="ghost" disabled={!online} onClick={changed}>刷新状态</Button>
    <MobileSheet title={sheet?.kind === "plan" ? "审阅交易计划" : "审阅模拟交易"} open={sheetOpen} dirty={dirty} dismissible={!busy} close={() => setSheetOpen(false)} onClosed={() => setSheet(undefined)}>
      {account && sheet?.kind === "order" && <TradingOrderSheet key={`${sheet.action}-${sheet.order?.ticket || "new"}`} account={account} online={!disabled} order={sheet.order} action={sheet.action} changed={changed} stateChanged={(d, b) => { setDirty(d); setBusy(b); stateChanged(d, b); }} />}
      {account && sheet?.kind === "plan" && <TradingPlanSheet accountId={account.id} plan={account.plans.find(p => p.id === sheet.plan.id) || sheet.plan} disabled={disabled} changed={changed} busyChanged={b => { setBusy(b); stateChanged(false, b); }} />}
    </MobileSheet>
  </div>;
}
