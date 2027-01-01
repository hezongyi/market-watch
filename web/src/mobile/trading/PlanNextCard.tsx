import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { ChartCandlestick, ChevronRight, Maximize2 } from "lucide-react";
import { useOverlayActive } from "../WatchOverlays";
import { Plot } from "./EntryChart";
import { money } from "./format";
import { pnlDecimal, summarizePnl } from "./orderPnl";
import { useEntryBars } from "./planBars";
import { ruleQuery } from "./PlanOverview";
import { planNext } from "./planNext";
import TradeChartPage from "./TradeChartPage";
import type { PlanPage } from "./planRoute";
import type { Account, Plan } from "./trading";
import "./plan-next.css";

export type NextProps = {
  plan: Plan;
  account: Account;
  cached: boolean;
  status: ReactNode;
  navigate: (page: PlanPage, query?: URLSearchParams) => void;
  showOrders: () => void;
  notice?: ReactNode;
};
type Model = ReturnType<typeof planNext>;
type ChartData = ReturnType<typeof useEntryBars>;

function NextChart({
  model,
  account,
  plan,
  cached,
  existing,
}: { model: Model; existing?: ChartData } & Pick<NextProps, "account" | "plan" | "cached">) {
  const { step, symbol, tick, levels, digits, held, comparable } = model;
  const signal = step?.condition?.signal,
    capture = step?.condition?.capture;
  const entry = step?.intent.symbol === symbol;
  const points = entry && !held && signal?.basis === "trend" ? signal.points : undefined;
  const source =
    (entry && (signal ?? capture ?? step?.stop_source)) ||
    account.exit_sources?.[symbol] ||
    account.capture_sources?.[symbol];
  const frame = (entry && (signal?.timeframe ?? capture?.timeframe ?? step?.initial_stop_v1?.timeframe)) || "H4";
  const [expanded, setExpanded] = useState(false);
  const active = useOverlayActive();
  const loaded = useEntryBars(
    existing ? undefined : source,
    frame,
    points?.[0]?.start,
    !cached && comparable && (active || expanded),
    { keepPreview: true },
  );
  const chart = existing ?? loaded;
  const bars = chart.bars?.length ? chart.bars : chart.previous;
  const available = !!chart.bars?.length && comparable && !cached;
  if (!comparable || !source || source.composite_id.startsWith("mt4-btc:") || !bars?.length)
    return (
      <button type="button" className="next-empty" disabled={!chart.failed || cached} onClick={chart.retry}>
        {chart.failed
          ? "暂无 K 线 · 点击重试"
          : cached || !comparable || !source || source.composite_id.startsWith("mt4-btc:") || chart.empty
            ? "暂无可核实的 K 线"
            : "读取 " + frame + " K 线…"}
      </button>
    );
  const limit = 9;
  const plot = (large: boolean) => (
    <Plot
      bars={bars}
      points={points}
      large={large || levels.length > 5}
      stopFrame={frame}
      planLevels={levels.slice(0, limit).map((l) => ({ ...l, color: "var(--" + l.color + ")" }))}
      preview={{ digits }}
    />
  );
  return (
    <>
      <button
        type="button"
        className="entry-chart next-chart"
        disabled={!available && !chart.failed}
        onClick={() => (available ? setExpanded(true) : chart.retry())}
        aria-label={available ? "放大计划图表" : "重试读取图表"}
      >
        <span className="next-meta">
          <ChartCandlestick size={15} />
          {frame} · {available ? "已收盘" : "上次记录"}
          {points ? " · 趋势线" : ""}
          {levels.length > limit ? " · 部分价位" : ""}
          <Maximize2 size={15} />
        </span>
        {plot(false)}
      </button>
      {expanded && available && (
        <TradeChartPage
          context={account.id + ":" + plan.id + ":" + plan.approved_version}
          online={!cached}
          symbol={symbol}
          source={source}
          tick={tick}
          bars={bars}
          points={points}
          frame={frame}
          actions={[]}
          levels={levels}
          fallback={plot(true)}
          close={() => setExpanded(false)}
        />
      )}
    </>
  );
}

export default function PlanNextCard({
  account,
  plan,
  cached,
  navigate,
  showOrders,
  status,
  chart,
  notice,
}: NextProps & { chart?: ChartData }) {
  const [, refresh] = useState(0);
  const model = planNext(account, plan, cached, Date.now());
  const { action, held, orders, positions, pending, stops, live, comparable, working, symbol } = model;
  const { progress } = action;
  const verified = plan.workflow?.watch_verified_at;
  const observed = account.snapshot.quotes?.[symbol]?.observed_at;
  const ruleAt = Math.min(
    ...(plan.rules ?? [])
      .filter((r) => r.state === "waiting" && Number(r.observed_at) + 15000 >= Date.now())
      .map((r) => r.observed_at || Infinity),
  );
  useEffect(() => {
    if (cached) return;
    const timers = [verified, observed, ruleAt].flatMap((at) =>
      at && Number.isFinite(at) && at + 15001 > Date.now()
        ? [window.setTimeout(() => refresh((x) => x + 1), at + 15001 - Date.now())]
        : [],
    );
    return () => timers.forEach((t) => clearTimeout(t));
  }, [verified, observed, ruleAt, cached]);
  const summary = held ?? orders;
  const pnl = summarizePnl(positions);
  const stale = !live || working || !!notice;
  const stop =
    summary && summary.sl.count < (held ? positions : pending).length
      ? summary.sl.count + " / " + (held ? positions : pending).length + " 笔"
      : stops.length > 1
        ? "分层查看"
        : (summary?.sl.value ?? "—");
  const openRules = () =>
    working || notice
      ? navigate("timeline")
      : action.rule
        ? navigate("rule", ruleQuery(action.rule))
        : navigate("rules");
  return (
    <section className="hero plan-next-card" aria-label="计划状态">
      <div className="spread next-head">
        <span className="kicker" data-steady={live && action.state === "持续值守"}>
          <span className="pulse" />
          {notice ? "需要处理" : !live ? "上次核实" : (action.state ?? "下一步")}
        </span>
        {status}
        {progress && (
          <small>
            当前 <b className="blue">{progress.value.toFixed(2)}R</b>
          </small>
        )}
      </div>
      <button type="button" className="focus" onClick={openRules}>
        <span className="focusTitle">
          {action.title}
          <ChevronRight size={19} />
        </span>
        {action.lines.map((line, i) => {
          const [condition, ...rest] = line.split("  ");
          return (
            <span className="muted next-condition" key={i}>
              <span>{condition.split(/(\d+\.\d+)/).map((part, k) => (k % 2 ? <b key={k}>{part}</b> : part))}</span>
              {rest.length > 0 && <span>{rest.join(" ")}</span>}
            </span>
          );
        })}
        {progress && (
          <>
            <span
              className="track"
              style={
                {
                  "--progress": Math.max(0, Math.min(1, progress.value / progress.goal)) * 100 + "%",
                } as CSSProperties
              }
              role="img"
              aria-label={"当前 " + progress.value.toFixed(2) + "R，目标 " + progress.goal + "R"}
            >
              <span className="bar" />
              <i className="point" />
              {progress.goal > 1 && <i className="tick" style={{ left: 100 / progress.goal + "%" }} />}
            </span>
            <span className="scale">
              <span>入场 0R</span>
              {progress.goal === 2 && <span>1R{progress.protectedNow ? " 已保本" : ""}</span>}
              <span>{progress.goal}R 触发</span>
            </span>
          </>
        )}
      </button>
      {notice && <div className="next-review">{notice}</div>}
      <NextChart
        key={account.id + ":" + plan.id + ":" + plan.approved_version}
        model={model}
        plan={plan}
        account={account}
        existing={chart}
        cached={cached}
      />
      {summary && comparable ? (
        <button type="button" className="metrics" onClick={held ? () => navigate("positions") : showOrders}>
          <span>
            <small>{held ? (stale ? "上次持仓" : "管理持仓") : stale ? "上次挂单" : "管理挂单"}</small>
            <strong>
              {held ? positions.length + " 笔" : pending.length + " 票"} · {summary.lots} 手
            </strong>
          </span>
          <span>
            <small>
              {summary.sl.count < (held ? positions : pending).length
                ? "保护覆盖"
                : stale
                  ? "快照止损"
                  : held
                    ? "有效止损"
                    : "初始止损"}
            </small>
            <strong>{stop}</strong>
          </span>
          {held ? (
            <span>
              <small>
                {stale ? "上次盈亏" : "浮盈亏"} · {account.identity.currency}
              </small>
              <strong className={pnl.missing ? "" : pnl.total < 0n ? "trade-loss" : "trade-gain"}>
                {pnl.missing ? "待核对" : (pnl.total > 0n ? "+" : "") + money(pnlDecimal(pnl.total))}
              </strong>
            </span>
          ) : (
            <span>
              <small>管理持仓</small>
              <strong>{working ? "待核对" : "0 手"}</strong>
            </span>
          )}
          <ChevronRight size={15} />
        </button>
      ) : (
        <button
          className="next-empty"
          type="button"
          onClick={positions.length ? () => navigate("positions") : pending.length ? showOrders : openRules}
        >
          {positions.length || pending.length
            ? "查看逐票详情"
            : working
              ? "挂单回执待确认"
              : notice
                ? "查看过程记录"
                : "查看入场规则"}{" "}
          ›
        </button>
      )}
    </section>
  );
}
