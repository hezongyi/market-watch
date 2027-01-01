import { useTradingEnvironment } from "./environment";
import { useEffect, useState } from "react";
import { readSnapshot } from "../cache";
import { Info } from "lucide-react";
import { errorMessage } from "../../api";
import MobileSelect from "../MobileSelect";
import MobileSheet from "../MobileSheet";
import { displayTime } from "../displayTime";
import EquityChart from "./EquityChart";
import MonthlyPnl, {type MonthlySelection} from "./MonthlyPnl";
import { money } from "./format";
import { equityReadingKeys, type EquityReading, type TradingSession, type Account } from "./trading";
import { planPresentation } from "./planPresentation";
import { plansForTicket } from "./trading";
import { Button } from "../components/ui/button";

// Disk restoration only supplies display values. A newer broker read always wins.
function useLastReading(session: TradingSession, key: string) {
  const [, redraw] = useState(0);
  useEffect(() => {
    if (!session.profile || session.readings.has(key)) return;
    let active = true;
    void readSnapshot<EquityReading>(session.profile, key).then(row => {
      if (active && row && !session.readings.has(key)) {
        session.readings.set(key, row.value);
        redraw(n => n + 1);
      }
    }).catch(() => {});
    return () => { active = false; };
  }, [session, key]);
  return session.readings.get(key);
}

export default function TradingOverview({ session, account, online, stale, unavailable, active, refresh, changed, selectMonth, openPlans, openOrders, openAttention, openHistory, verifiedRead }: {
  session: TradingSession; account: Account; online: boolean; stale: boolean; unavailable: boolean; active: boolean; refresh: number; changed(): void; selectMonth(value:MonthlySelection):void;
  openPlans(): void; openOrders(group: "position" | "pending"): void; openAttention(): void; openHistory(): void; verifiedRead: boolean;
}) {
  const { trading } = useTradingEnvironment();
  const [details, setDetails] = useState(false);
  const [confirm, setConfirm] = useState<{ at: number; key: string }>();
  const [reference, setReference] = useState<{ year: number | null; previous: number | null; key: string }>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const { snapshot, equity_risk: risk, identity: { currency } } = account;
  const keys = equityReadingKeys(account);
  const lastReal = useLastReading(session, keys.real), savedDrawdown = useLastReading(session, keys.drawdown);
  const lastDrawdown = risk?.year == null || savedDrawdown?.year === risk.year ? savedDrawdown : undefined;
  const value = risk?.real_equity ?? lastReal?.value;
  const currentPct = risk?.percent == null ? null : Number(risk.percent);
  const pct = currentPct ?? (lastDrawdown ? Number(lastDrawdown.value) : null);
  const band = currentPct == null ? lastDrawdown?.band : risk?.band;
  const retained = (risk?.real_equity == null && value != null) || (currentPct == null && pct != null);
  function close() { setDetails(false); setConfirm(undefined); setReference(undefined); setError(""); }
  async function applyReference() {
    if (!reference) return;
    setBusy(true); setError("");
    try { await trading.setEquityYear(account.id, reference.year, reference.previous, reference.key); changed(); close(); }
    catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  }
  async function resume() {
    if (!confirm) return;
    setBusy(true); setError("");
    try { await trading.resumeEquity(account.id, confirm.at, confirm.key); changed(); close(); }
    catch (e) { setError(errorMessage(e)); }
    finally { setBusy(false); }
  }

  const monthly = <MonthlyPnl accountId={account.id} accountIds={account.archive_account_ids} archived={account.identity.environment==="archived"} currency={currency} active={active && online} refresh={refresh} hour={Math.floor((snapshot.captured_at || 0) / 3600000)} select={selectMonth}/>;
  const loaded = verifiedRead;
  const count = (value: number, partial: boolean) => !loaded || !online ? "—" : `${partial ? "≥" : ""}${value}`;
  const ordersPartial = (account.page?.next_order_offset != null && account.page.positions_total==null) || !snapshot.complete;
  const plansPartial = account.page?.next_plan_offset != null || !!account.page?.cursor;
  const counts=account.page?.counts;
  const watchPartial = plansPartial && counts?.watching==null && account.page?.watching_total==null;
  const partial = ordersPartial || watchPartial;
  const status = partial ? "数据未完整 · 数量按已加载内容显示" : "";
  const conflictedPlans = new Set(Object.keys(snapshot.protection_conflicts || {}).flatMap(ticket => plansForTicket(account.plans, ticket).map(p => p.id)));
  const attentionPlans = account.plans.filter(p => (!p.workflow && conflictedPlans.has(p.id)) || planPresentation(p).group==="attention");
  const watchingCount = account.plans.filter(p => planPresentation(p).group==="watch").length;
  if (account.identity.environment==="archived") return <>
    <section className="trading-archive-overview" aria-label="归档账户">
      <strong>{account.archive_account_ids?"全部归档账户":"账户已归档"}</strong>
      <span>{account.archive_account_ids?`${account.archive_account_ids.length} 个历史账户 · ${currency}`:"实时值守、持仓和挂单不可用"}</span>
      <Button variant="outline" onClick={openHistory}>查看历史订单与资金流水</Button>
    </section>
    <EquityChart archived session={session} accountId={account.id} accountIds={account.archive_account_ids} currency={currency}
      active={active && online} year={new Date().getFullYear()} refresh={refresh} complete hour={0} />{monthly}
  </>;
  return <>
    {active && status && <div className="trading-overview-status" role="status">{status}</div>}
    <section className="trading-assets" aria-label="账户资金" data-stale={stale || undefined}>
      <button type="button" className="equity-head" onClick={() => setDetails(true)} aria-haspopup="dialog">
        <span className="equity-primary"><span className="equity-label">真实权益 <small>{currency}</small> <Info size={13} /></span>
          <strong>{value == null ? "待计算" : money(value)}</strong></span>
        <span className="equity-comparison"><span className="equity-label">最大回撤</span>
          <b data-band={band}>{pct == null ? "待计算" : (pct < 0 ? "−" : pct > 0 ? "+" : "") + Math.abs(pct).toFixed(2) + "%"}</b></span>
      </button>
      <dl className="equity-facts">{[["账户权益", snapshot.equity], ["余额", snapshot.balance], ["可用保证金", snapshot.free_margin]].map(([label, amount]) =>
        <div key={label}><dt>{label}</dt><dd>{amount == null ? "—" : money(amount)}</dd></div>)}</dl>
    </section>
    <section className="trading-runtime-summary" aria-label="OMS运行摘要" data-stale={stale || undefined}>
      <button type="button" disabled={!online} onClick={openPlans}><strong>{count(counts?.watching??account.page?.watching_total??watchingCount, watchPartial)}</strong><span>值守计划</span></button>
      <button type="button" disabled={!online} onClick={() => openOrders("position")}><strong>{count(account.page?.positions_total??snapshot.orders.filter(o => o.status === "position").length, ordersPartial)}</strong><span>持仓</span></button>
      <button type="button" disabled={!online} onClick={() => openOrders("pending")}><strong>{count(account.page?.pending_total??snapshot.orders.filter(o => o.status === "pending").length, ordersPartial)}</strong><span>挂单</span></button>
    </section>
    <EquityChart key={account.id} session={session} accountId={account.id} currency={currency} active={active && online} year={risk?.calendar_year ?? risk?.year ?? new Date().getFullYear()}
      refresh={refresh} complete={!!risk?.hour_complete} hour={Math.floor((snapshot.captured_at || 0) / 3600000)} stale={stale} />
    {monthly}
    {(counts?.processing??attentionPlans.length) > 0 && <button className="trading-attention-summary" type="button" disabled={!online} onClick={openAttention}>
      <strong>需要处理 {counts?.processing??attentionPlans.length}{plansPartial && !counts ? "+" : ""} 项</strong><span>{attentionPlans.slice(0, 2).map(p => conflictedPlans.has(p.id) ? "券商保护待核对" : planPresentation(p).detail).join(" · ")}</span>
    </button>}
    <MobileSheet title={confirm ? "恢复本账户开仓？" : "真实权益与年度回撤"} open={details} dismissible={!busy} close={close}>
      <div className="mobile-trading equity-detail">
        {confirm ? <p>恢复后，已批准计划可以继续新增风险。每次提交仍会试算年度回撤。</p> : <>
          <p>假设所有持仓按止损价退出，所有挂单按委托价成交后也按止损价退出，账户预计剩余的金额。跳空、滑点和成交费用会影响实际结果。</p>
          {retained && <p>概览保留了上次有效的计算结果。</p>}
          {risk?.reason && <p>{risk.reason}</p>}
          {risk?.paused && <p>已暂停开仓</p>}
          {risk?.basis_reason && <p role="status">{risk.basis_reason}</p>}
          <dl className="mobile-facts">
            <div><dt>风控年度</dt><dd><MobileSelect label="风控参考年度" disabled={busy || unavailable || !risk?.years?.length}
              value={String(reference ? reference.year ?? "auto" : risk?.fixed_year ?? "auto")}
              items={[{value:"auto", label:"跟随当前年度"}, ...(risk?.years || []).map(y => ({value:String(y), label:y+" 年"}))]}
              onChange={v => { const year = v === "auto" ? null : Number(v); setError("");
                setReference(year === (risk?.fixed_year ?? null) ? undefined : {year, previous:risk?.fixed_year ?? null, key:crypto.randomUUID()}); }} /></dd></div>
            {reference && <div><dt>切换后重新计算</dt><dd><Button disabled={busy || unavailable} onClick={() => void applyReference()}>应用参考年度</Button></dd></div>}
            <div><dt>当前参考年度</dt><dd>{risk?.year ?? "—"} · UTC+8</dd></div>
            <div><dt>开始观测</dt><dd>{displayTime(risk?.started_at ?? undefined)}</dd></div>
            <div><dt>账户权益高点</dt><dd>{money(risk?.peak ?? undefined)} {currency}</dd></div>
            {risk?.difference != null && <div><dt>距比较高点</dt><dd>{money(risk.difference)} {currency}</dd></div>}
            <div><dt>高点时间</dt><dd>{displayTime(risk?.peak_at ?? undefined)}</dd></div>
            {risk?.adjusted_peak && Number(risk.peak) !== Number(risk.adjusted_peak) && <div><dt>出入金校正后高点</dt><dd>{money(risk.adjusted_peak)} {currency}</dd></div>}
          </dl>
          <p className="more-description">卡片的「最大回撤」表示当前真实权益相对所选年度账户权益高点的变化，已校正出入金。达到 5% 提醒关注，达到 10% 预警，超过 15% 暂停新增风险。撤单、减仓和收紧止损仍可操作。</p>
        </>}
        {error && <p role="alert">{error}</p>}
        {risk?.paused && !reference && <Button disabled={busy || unavailable || currentPct == null || currentPct < -15}
          onClick={() => confirm ? void resume() : risk.paused_at && setConfirm({ at: risk.paused_at, key: crypto.randomUUID() })}>{busy ? "处理中…" : confirm ? "确认恢复开仓" : "手动恢复开仓"}</Button>}
        {risk?.paused && (currentPct == null || currentPct < -15) && <p className="more-description">回撤回到 15% 以内且数据有效后可恢复。</p>}
      </div>
    </MobileSheet>
  </>;
}
