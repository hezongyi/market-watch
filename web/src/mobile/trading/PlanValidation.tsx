import HistoryRange, {
  historyLabel,
  type HistoryMode,
  type RangeInput,
} from "./HistoryRange";
import { useEffect, useRef, useState } from "react";
import { Button } from "../components/ui/button";
import MobileSheet from "../MobileSheet";
import { useTradingEnvironment } from "./environment";
import type { Account, Plan } from "./trading";
import "./validation.css";
import { displayTime, displayOffset } from "../displayTime";
import CandleSurface from "./CandleSurface";
import type { PlanBar } from "./PlanCandleChart";
import type { ExitLinePoint } from "./trading";

const time = (at: number) => displayTime(at).replace(/ UTC[+-].*$/, "");
const path = "/trading/validations";
const issues: Record<string, string> = {
  MANAGEMENT_STALE: "账户巡检未确认，请检查交易后台",
  COMPUTE_STALE: "行情计算停滞，请检查计算服务",
  STOP_MISSING: "存在无止损持仓，请先核对保护",
  ROLL_OVERDUE: "已过换柱复核时间",
  PENDING_UNVERIFIED: "挂单待确认",
  QUOTE_STALE: "报价停更，请检查该品种行情",
  BRIDGE_OFFLINE: "桥接离线",
  SNAPSHOT_STALE: "快照已过期",
  MARKET_CLOSED: "休市等待",
  ACCOUNT_DISABLED: "交易许可关闭",
  COMMAND_PENDING: "有未决指令，请先核对回执",
  WATCH_UNVERIFIED: "值守情况待核实",
  MINUTE_BACKLOG: "分钟数据积压",
  PROTECTION_CHANGED: "保护与快照不符",
  DEPENDENCY_PENDING: "等待下一次券商快照",
  INSTRUMENT_CHANGED: "品种或交易权限已变化",
  TRADING_ALLOWED: "券商交易权限关闭",
  EA_ONLINE: "终端程序离线",
  BROKER_ONLINE: "券商离线",
  COMPLETE: "快照不完整",
  SNAPSHOT_ERRORS: "快照存在异常",
};
const labels: Record<string, string> = {
  queued: "排队中",
  running: "正在验证",
  failed: "未通过",
  passed: "模拟通过",
  unknown: "无法判断",
  excluded: "不适用",
  not_triggered: "未触发",
  empty: "无适用场景",
};
type Chart = {
  bars: PlanBar[];
  points: ExitLinePoint[];
  frame: string;
  digits: number;
  start: number;
};
type Frame = {
  kind?: string;
  version?: number;
  occurred_at?: number;
  action?: string;
  status?: string;
  code?: string;
  price?: string;
  fill?: string;
  unordered?: boolean;
  command?: number;
  ticket?: number;
  bar?: PlanBar;
  target?: { price: string };
  bridge?: string;
  fault?: string;
  at: number;
  risk?: string;
  unresolved?: number;
  quotes?: Record<string, { bid: string; ask: string }>;
  quote: { bid: string; ask: string };
  state: string;
  actions: { action: string }[];
  receipts?: {
    action: string;
    state: string;
    ticket?: string;
    verified: boolean;
    code?: string;
  }[];
  orders: {
    ticket: string;
    symbol?: string;
    status: string;
    lots: string;
    open_price: string;
    sl: string;
    tp: string;
    close_price?: string;
  }[];
};
type Report = {
  run_id: string;
  at?: number;
  until?: number;
  versions?: { version: number; approved_at: number }[];
  coverage_window?: {
    start: number;
    end: number;
    count?: number;
    gaps?: number;
    first_gap?: number[];
  };
  mode?: HistoryMode | "quick" | "fault" | "account";
  coverage?: {
    plan_id: string;
    version: number;
    symbol: string;
    missing: string[];
  }[];
  replay_available?: boolean;
  trace_expired?: boolean;
  plan_id?: string;
  version?: number;
  candidate_version?: number;
  affected?: number;
  excluded_pending?: number;
  status: string;
  verdict?: string;
  created_at: number;
  origin: string;
  error?: string;
  missing?: string[];
  check: {
    symbol: string;
    direction?: string;
    timeframe?: string;
    inspected_at?: number;
    quote_at?: number;
    blockers: string[];
    stamp?: { captured_at: number };
    checked_at: number;
    last_bar_end?: number;
    missing_period?: number[];
    simulated_open?: number;
    snapshot_simulation?: boolean;
    market_open?: boolean;
    workflow?: {
      watch_reliable?: boolean;
      tickets?: number;
      protected?: number;
      positions?: number;
      pending?: number;
    };
  };
  assumptions: string[];
  cases?: {
    performance?: {
      held_ms: number;
      open_lots: string;
      initial_risk?: string;
      realized?: string;
      r_multiple?: string;
      low?: string;
      high?: string;
      floating?: string;
    };
    code: string;
    title: string;
    reason: string;
    outcome: string;
  }[];
  chart?: Chart;
  evidence?: Frame[];
  next_offset?: number;
};
const title = (r: Report) =>
  r.error || labels[r.verdict || r.status] || "读取报告";
const waiting = (r?: Report) =>
  r?.status === "queued" || r?.status === "running";
type Props = {
  account: Account;
  plan?: Plan;
  draft?: boolean;
  current?: boolean;
  candidate?: boolean;
};

export default function PlanValidation(props: Props) {
  const { virtual } = useTradingEnvironment();
  if (virtual) return null;
  return (
    <Panel
      key={JSON.stringify([
        props.account.id,
        props.plan?.id,
        props.plan?.version,
        props.draft && props.plan?.spec,
      ])}
      {...props}
    />
  );
}

function Panel({ account, plan, draft, current, candidate }: Props) {
  const { api } = useTradingEnvironment();
  const [open, show] = useState(false),
    [report, set] = useState<Report>(),
    [error, warn] = useState("");
  const [busy, lock] = useState(false),
    [rows, list] = useState<Report[]>([]),
    [next, page] = useState<number>();
  const [scenario, pick] = useState(""),
    [offset, seek] = useState(0);
  const active = useRef<AbortController | undefined>(undefined);
  const query = new URLSearchParams({ account_id: account.id });
  const begin = () => {
    active.current?.abort();
    warn("");
    lock(true);
    return (active.current = new AbortController()).signal;
  };
  const close = () => {
    active.current?.abort();
    lock(false);
    show(false);
    pick("");
    seek(0);
  };
  useEffect(() => () => active.current?.abort(), []);
  async function request<T>(url: string, body: unknown, done: (r: T) => void) {
    const signal = begin();
    try {
      const data = await api<T>(url, body, signal);
      if (!signal.aborted) done(data);
    } catch (e) {
      if (!signal.aborted)
        warn(e instanceof Error ? e.message : "读取失败，请重试");
    } finally {
      if (!signal.aborted) lock(false);
    }
  }
  function launch(
    original?: string,
    mode: NonNullable<Report["mode"]> = "quick",
    range?: RangeInput,
  ) {
    if (mode === "account" || mode === "fault" || (!original && !plan)) return;
    const source = original
      ? { source_run_id: original }
      : range
        ? { plan_id: plan!.id, ...range }
        : draft
          ? { draft_spec: plan!.spec }
          : {
              plan_id: plan!.id,
              version: current ? plan!.approved_version : plan!.version,
              ...(candidate ? { candidate_version: plan!.version } : {}),
              ...(current
                ? {
                    origin: "current",
                    snapshot: {
                      guard: account.validation_guard,
                      generation: account.generation,
                      sequence: account.sequence,
                      captured_at: account.snapshot.captured_at,
                    },
                  }
                : {}),
            };
    show(true);
    pick("");
    seek(0);
    set(undefined);
    void request<Report>(
      historyLabel(mode) ? path + "/replay" : path,
      {
        ...source,
        mode,
        account_id: account.id,
        idempotency_key: crypto.randomUUID(),
      },
      set,
    );
  }
  function history(start = 0) {
    show(true);
    set(undefined);
    pick("");
    seek(0);
    if (plan) query.set("plan_id", plan.id);
    void request<{ items: Report[]; next_offset?: number }>(
      path + "?" + query + "&offset=" + start,
      undefined,
      (r) => {
        list((old) => (start ? [...old, ...r.items] : r.items));
        page(r.next_offset);
      },
    );
  }
  function read(id: string, code = "", start = 0) {
    if (code) query.set("scenario", code);
    void request<Report>(
      path + "/" + encodeURIComponent(id) + "?" + query + "&offset=" + start,
      undefined,
      (r) => {
        set(r);
        pick(code);
        seek(start);
      },
    );
  }
  useEffect(() => {
    if (!open || !report || busy || error || (!waiting(report) && report.cases))
      return;
    const timer = setInterval(() => {
      if (!document.hidden) read(report.run_id);
    }, 1200);
    return () => clearInterval(timer);
  }, [open, report, busy, error]);
  const diagnostic = report?.mode === "account" || report?.mode === "fault";
  const commonGap =
    report?.mode === "quick" &&
    report.missing?.length &&
    report.cases?.length &&
    report.cases.some((c) => c.outcome === "unknown") &&
    report.cases
      .filter((c) => c.outcome !== "excluded")
      .every(
        (c) =>
          c.outcome === "unknown" && c.reason === report.missing?.join("；"),
      )
      ? report.missing
      : undefined;
  const cases = [...(report?.cases || [])].sort(
    (a, b) =>
      ["failed", "unknown", "not_triggered", "passed", "excluded"].indexOf(
        a.outcome,
      ) -
      ["failed", "unknown", "not_triggered", "passed", "excluded"].indexOf(
        b.outcome,
      ),
  );
  return (
    <>
      <Button
        type="button"
        variant="plain"
        disabled={busy}
        onClick={() => (!plan ? history() : report ? show(true) : launch())}
      >
        {plan
          ? report
            ? "上次验证 · " + title(report)
            : "验证计划"
          : "计划验证记录"}
      </Button>
      {plan && !draft && !candidate && (
        <Button
          type="button"
          variant="plain"
          disabled={busy}
          onClick={() => history()}
        >
          历史复查
        </Button>
      )}
      {open && (
        <MobileSheet
          className="trading-sheet"
          title={scenario || (report ? "验证报告" : "计划验证记录")}
          close={close}
          onBack={
            scenario
              ? () => read(report!.run_id)
              : report
                ? () => history()
                : undefined
          }
        >
          <div className="oms-validation">
            <small>
              隔离模拟 · 未向券商发单 · {displayOffset(report?.created_at)}
            </small>
            {error && <p role="alert">{error}</p>}
            {busy && <small role="status">正在读取…</small>}
            {!report && !busy && (
              <>
                {plan && !draft && !candidate && (
                  <HistoryRange
                    version={plan.version}
                    run={(mode, range) => launch(undefined, mode, range)}
                  />
                )}
                {!rows.length && !error && <p>暂无验证记录</p>}
                {rows.map((r) => (
                  <button
                    type="button"
                    key={r.run_id}
                    onClick={() => read(r.run_id)}
                  >
                    {historyLabel(r.mode)} {r.check.symbol}{" "}
                    {r.check.direction?.startsWith("buy")
                      ? "做多"
                      : r.check.direction?.startsWith("sell")
                        ? "做空"
                        : ""}{" "}
                    {r.check.timeframe} · {title(r)}
                    <small>
                      {time(r.created_at)} ·{" "}
                      {r.mode === "investigate"
                        ? "原始事件"
                        : r.coverage
                          ? r.coverage.length + " 份计划"
                          : r.version
                            ? "版本 " + r.version
                            : "草稿"}
                    </small>
                  </button>
                ))}
                {next != null && (
                  <Button type="button" onClick={() => history(next)}>
                    更多记录
                  </Button>
                )}
                {plan && (
                  <Button type="button" onClick={() => launch()}>
                    按当前版本验证
                  </Button>
                )}
              </>
            )}
            {report && !scenario && (
              <>
                <strong>
                  {report.check.symbol} · {report.check.timeframe}{" "}
                  {report.mode !== "quick" && title(report)}
                </strong>
                {historyLabel(report.mode) ? (
                  <>
                    <strong>
                      {historyLabel(report.mode)}{" "}
                      {report.version ? "v" + report.version : ""}
                    </strong>
                    <small>
                      {displayTime(report.at)} 至 {displayTime(report.until)}
                    </small>
                    {report.versions?.map((v) => (
                      <small key={v.version}>
                        v{v.version} 批准 · {displayTime(v.approved_at)}
                      </small>
                    ))}
                    {report.coverage_window && (
                      <small>
                        原版可用范围 {displayTime(report.coverage_window.start)}{" "}
                        至 {displayTime(report.coverage_window.end)}
                        {report.coverage_window.count != null && (
                          <>
                            {" "}
                            · {report.coverage_window.count} 根分钟柱 ·{" "}
                            {report.coverage_window.gaps} 处不连续
                          </>
                        )}
                        {report.coverage_window.first_gap && (
                          <>
                            {" "}
                            · 首处{" "}
                            {report.coverage_window.first_gap
                              .map((t) => displayTime(t))
                              .join(" 至 ")}
                          </>
                        )}
                      </small>
                    )}
                  </>
                ) : (
                  <>
                    {" "}
                    <small>
                      {report.candidate_version && (
                        <>
                          假设调整 v{report.candidate_version} 获批 · 影响{" "}
                          {report.affected} 票 · 不含 {report.excluded_pending}{" "}
                          余挂
                          <br />
                        </>
                      )}
                      {report.mode === "account"
                        ? "账户联合演练"
                        : report.mode === "fault"
                          ? "异常演练"
                          : "快速验证"}{" "}
                      ·{" "}
                      {report.coverage
                        ? report.coverage.length + " 份计划"
                        : report.version
                          ? "版本 " + report.version
                          : "草稿"}{" "}
                      ·{" "}
                      {report.origin === "current"
                        ? "从当前状态"
                        : "从启动开始"}{" "}
                      · {time(report.created_at)}
                    </small>
                    <p>
                      {report.check.stamp?.captured_at && (
                        <small>
                          快照 {time(report.check.stamp.captured_at)} ·{" "}
                        </small>
                      )}
                      <strong>当前执行条件</strong> ·{" "}
                      {time(report.check.checked_at)}
                      <br />
                      {report.check.blockers
                        .map((code) =>
                          code === "QUOTE_STALE" &&
                          report.check.market_open === false
                            ? "休市期间无新报价"
                            : (issues[code] ?? code),
                        )
                        .join("、") || "未发现阻断项"}
                    </p>
                    {report.origin === "current" &&
                      report.check.workflow?.watch_reliable && (
                        <small>
                          持仓 {report.check.workflow.positions} · 挂单{" "}
                          {report.check.workflow.pending} · 已设止损{" "}
                          {report.check.workflow.protected}/
                          {report.check.workflow.tickets} 票
                        </small>
                      )}
                    <small>
                      报价{" "}
                      {report.check.quote_at
                        ? time(report.check.quote_at)
                        : "待核实"}{" "}
                      · 巡检{" "}
                      {report.check.inspected_at
                        ? time(report.check.inspected_at)
                        : "待核实"}
                    </small>
                  </>
                )}
                {report.coverage && (
                  <details>
                    <summary>覆盖清单</summary>
                    {report.coverage.map((p, i) => (
                      <small key={p.plan_id}>
                        {i + 1} · {p.symbol} v{p.version} ·{" "}
                        {p.missing.join("、") || "已冻结"}
                      </small>
                    ))}
                  </details>
                )}
                {report.mode === "quick" && (
                  <section aria-live="polite">
                    <strong>模拟执行结果 · {title(report)}</strong>
                    {report.check.snapshot_simulation && report.check.quote_at && (
                      <small>
                        基于 {time(report.check.quote_at)} 的最后报价模拟续接，仅验证规则
                      </small>
                    )}
                    {report.check.last_bar_end && (
                      <small>
                        已确认收盘柱截至 {time(report.check.last_bar_end)}
                      </small>
                    )}
                    {report.check.simulated_open && (
                      <small>
                        模拟开市 {time(report.check.simulated_open)}
                      </small>
                    )}
                  </section>
                )}
                <small>{report.assumptions.join(" · ")}</small>
                {commonGap ? (
                  <section>
                    <p>{commonGap.join("、")}</p>
                    {report.check.missing_period && (
                      <small>
                        待核实时段{" "}
                        {report.check.missing_period.map(time).join(" 至 ")}
                      </small>
                    )}
                    <small>
                      请先核实以上资料，再按当前版本重新验证。原计划未更改。
                    </small>
                    <details>
                      <summary>
                        受影响的{" "}
                        {cases.filter((c) => c.outcome === "unknown").length} 项
                      </summary>
                      {cases
                        .filter((c) => c.outcome === "unknown")
                        .map((c) => (
                          <p key={c.code}>{c.title}</p>
                        ))}
                    </details>
                  </section>
                ) : (
                  <>
                    {cases.map((c) => (
                      <button
                        type="button"
                        disabled={busy || c.outcome === "excluded"}
                        key={c.code}
                        onClick={() => read(report.run_id, c.code)}
                      >
                        {c.title} · {labels[c.outcome]}
                        <small>{c.reason}</small>
                      </button>
                    ))}
                  </>
                )}
                {error && (
                  <Button type="button" onClick={() => read(report.run_id)}>
                    重新读取
                  </Button>
                )}
                {!waiting(report) && !diagnostic && (
                  <>
                    {plan && (
                      <Button
                        type="button"
                        disabled={busy}
                        onClick={() => launch()}
                      >
                        按当前版本重新验证
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="outline"
                      disabled={busy || report.replay_available === false}
                      onClick={() => launch(report.run_id, report.mode)}
                    >
                      {report.replay_available === false
                        ? "原输入或构建已不可用"
                        : "按原输入复现"}
                    </Button>
                  </>
                )}
              </>
            )}
            {report && scenario && (
              <>
                <strong>{cases.find((c) => c.code === scenario)?.title}</strong>
                {cases
                  .filter((c) => c.code === scenario && c.performance)
                  .map(
                    ({ performance: s, code }) =>
                      s && (
                        <section key={code}>
                          <small>
                            有序报价 · 持有 {Math.floor(s.held_ms / 1000)} 秒 ·
                            剩余 {s.open_lots} 手
                          </small>
                          <small>
                            初始风险 {s.initial_risk ?? "待核实"} · 浮动区间{" "}
                            {s.low ?? "—"} 至 {s.high ?? "—"} USD
                          </small>
                          <small>
                            已实现净额 {s.realized ?? "资料不足"} · 最终 R{" "}
                            {s.r_multiple ?? "无法判定"}
                          </small>
                        </section>
                      ),
                  )}
                {report.chart && !!report.evidence?.length && (
                  <Exercise
                    key={report.run_id + scenario + offset}
                    chart={report.chart}
                    frames={report.evidence}
                  />
                )}
                {!report.evidence?.length && (
                  <p>
                    {report.trace_expired
                      ? "过程记录已过留存期限"
                      : "没有可核实的过程记录"}
                  </p>
                )}
                {report.evidence?.map((f, i) =>
                  historyLabel(report.mode) && !f.quote ? (
                    <section key={offset + i}>
                      <strong>
                        {time(f.at)} · {f.kind}
                      </strong>
                      <small>
                        {[
                          f.version && "v" + f.version,
                          f.command && "指令 " + f.command,
                          f.action,
                          f.ticket && "票 " + f.ticket,
                          f.status,
                          f.code,
                          f.price,
                          f.fill && "成交 " + f.fill,
                          f.unordered && "同刻顺序未知",
                        ]
                          .filter(Boolean)
                          .join(" · ")}
                      </small>
                      {f.occurred_at && (
                        <small>发生时间 {displayTime(f.occurred_at)}</small>
                      )}
                    </section>
                  ) : (
                    <details key={offset + i}>
                      <summary>
                        {time(f.at)} · {f.state}
                      </summary>
                      <small>
                        {f.quotes ? (
                          Object.entries(f.quotes).map(([k, v]) => (
                            <span key={k}>
                              {k} {v.bid} / {v.ask}
                              <br />
                            </span>
                          ))
                        ) : (
                          <>
                            Bid {f.quote.bid} · Ask {f.quote.ask}
                          </>
                        )}
                        {f.risk && (
                          <>
                            合计风险 {f.risk} USD · 未决 {f.unresolved} 笔
                          </>
                        )}
                      </small>
                      {f.fault && <strong>{f.fault}</strong>}
                      <small>
                        {f.actions.map((a) => a.action).join(" · ")}
                      </small>
                      {f.receipts?.map((receipt, j) => (
                        <small key={j}>
                          #{receipt.ticket ?? "—"} · {receipt.action} ·{" "}
                          {receipt.verified
                            ? "回执已核实"
                            : receipt.code || receipt.state}
                        </small>
                      ))}
                      {f.orders.map((o, j) => (
                        <p key={j}>
                          {o.symbol} #{o.ticket} · {o.status} · {o.lots} 手
                          <br />
                          {o.open_price} · SL {o.sl} · TP {o.tp || "—"}
                          {o.close_price && " · 平 " + o.close_price}
                        </p>
                      ))}
                    </details>
                  ),
                )}
                {offset > 0 && (
                  <Button
                    type="button"
                    onClick={() => read(report.run_id, scenario, offset - 20)}
                  >
                    上一页
                  </Button>
                )}
                {report.next_offset != null && (
                  <Button
                    type="button"
                    onClick={() =>
                      read(report.run_id, scenario, report.next_offset)
                    }
                  >
                    下一页
                  </Button>
                )}
              </>
            )}
          </div>
        </MobileSheet>
      )}
    </>
  );
}

function Exercise({ chart, frames }: { chart: Chart; frames: Frame[] }) {
  const [i, move] = useState(0),
    [ticket, select] = useState(""),
    [failed, fail] = useState(false);
  const frame = frames[i];
  const selected =
    frame.orders.find((o) => o.ticket === ticket) ?? frame.orders[0];
  const candles = new Map(chart.bars.map((b) => [b.start, b]));
  for (const step of frames.slice(0, i + 1))
    if (step.bar) candles.set(step.bar.start, step.bar);
  const bars = [...candles.values()];
  const raw = [
    { label: "目标", price: Number(frame.target?.price), color: "#a782cc" },
    {
      label: selected?.status === "pending" ? "在挂" : "成交",
      price: Number(selected?.open_price),
      color: "#4485dc",
    },
    { label: "SL", price: Number(selected?.sl), color: "#c55353" },
    { label: "TP", price: Number(selected?.tp), color: "#09977c" },
    { label: "退出", price: Number(selected?.close_price), color: "#a782cc" },
  ].filter((l) => l.price > 0);
  const levels = raw
    .filter((l, index) => raw.findIndex((r) => r.price === l.price) === index)
    .map((l) => ({
      ...l,
      label: raw
        .filter((r) => r.price === l.price)
        .map((r) => r.label)
        .join(" / "),
    }));
  const points = chart.points.every((p) => candles.has(p.start))
    ? chart.points
    : undefined;
  return (
    <section aria-label="查看演练">
      <strong>
        {chart.frame} · {time(frame.at)}
      </strong>
      <small>{time(chart.start)} 起为模拟报价 · 按事件绘制 Bid</small>
      <div className="validation-plot">
        {failed ? (
          "图表暂不可用，请查看下方逐票记录"
        ) : (
          <CandleSurface
            bars={bars}
            points={points}
            digits={chart.digits}
            levels={levels}
            select={() => {}}
            fail={() => fail(true)}
          />
        )}
      </div>
      {!points && <small>锚点超出当前图表范围</small>}
      <input
        type="range"
        aria-label="演练事件"
        min={0}
        max={frames.length - 1}
        value={i}
        onChange={(e) => move(+e.target.value)}
      />
      <small>
        第 {i + 1} / {frames.length} 个事件 ·{" "}
        {frame.bridge === "disconnected"
          ? "桥接中断"
          : "Bid " + frame.quote.bid + " · Ask " + frame.quote.ask}
      </small>
      {selected && (
        <select
          aria-label="模拟票据"
          value={selected.ticket}
          onChange={(e) => select(e.target.value)}
        >
          {frame.orders.map((o) => (
            <option key={o.ticket} value={o.ticket}>
              #{o.ticket} · {o.lots} 手
            </option>
          ))}
        </select>
      )}
      {frame.target && <small>趋势线目标 {frame.target.price}</small>}
      {selected && (
        <small>
          {selected.status === "pending" ? "在挂" : "成交"}{" "}
          {selected.open_price} · SL {selected.sl} · TP {selected.tp || "—"}
          {selected.close_price && " · 平 " + selected.close_price}
        </small>
      )}
    </section>
  );
}
