import { useEffect, useRef, useState } from "react";
import { Button } from "../components/ui/button";
import MobileSheet from "../MobileSheet";
import { useTradingEnvironment } from "./environment";
import type { Account, Plan } from "./trading";
import "./validation.css";

const path = "/trading/validations";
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
type Frame = {
  at: number;
  quote: { bid: string; ask: string };
  state: string;
  actions: { action: string }[];
  orders: {
    ticket: string;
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
  plan_id?: string;
  version?: number;
  status: string;
  verdict?: string;
  created_at: number;
  origin: string;
  error?: string;
  check: {
    symbol: string;
    blockers: string[];
    checked_at: number;
    market_open?: boolean;
  };
  assumptions: string[];
  cases?: { code: string; title: string; reason: string; outcome: string }[];
  evidence?: Frame[];
  next_offset?: number;
};
const time = (at: number) =>
  new Date(at + 28800000).toISOString().slice(0, 19).replace("T", " ");
const title = (r: Report) =>
  r.error || labels[r.verdict || r.status] || "读取报告";
const waiting = (r?: Report) =>
  r?.status === "queued" || r?.status === "running";
type Props = {
  account: Account;
  plan?: Plan;
  draft?: boolean;
  current?: boolean;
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

function Panel({ account, plan, draft, current }: Props) {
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
  function launch(original?: string) {
    if (!original && !plan) return;
    const source = original
      ? { source_run_id: original }
      : draft
        ? { draft_spec: plan!.spec }
        : {
            plan_id: plan!.id,
            version: current ? plan!.approved_version : plan!.version,
            ...(current
              ? {
                  origin: "current",
                  snapshot: {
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
      path,
      {
        ...source,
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
            <small>隔离模拟 · 未向券商发单 · UTC+8</small>
            {error && <p role="alert">{error}</p>}
            {busy && <small role="status">正在读取…</small>}
            {!report && !busy && (
              <>
                {!rows.length && !error && <p>暂无验证记录</p>}
                {rows.map((r) => (
                  <button
                    type="button"
                    key={r.run_id}
                    onClick={() => read(r.run_id)}
                  >
                    {r.check.symbol} · {title(r)}
                    <small>
                      {time(r.created_at)} ·{" "}
                      {r.version ? "版本 " + r.version : "草稿"}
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
                  {report.check.symbol} · {title(report)}
                </strong>
                <small>
                  {report.version ? "版本 " + report.version : "草稿"} ·{" "}
                  {report.origin === "current" ? "从当前状态" : "从启动开始"} ·{" "}
                  {time(report.created_at)}
                </small>
                <p>
                  验证时检查 ·{" "}
                  {report.check.market_open === false ? "闭市 · " : ""}
                  {report.check.blockers.join("、") || "未发现阻断项"}
                </p>
                <small>{report.assumptions.join(" · ")}</small>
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
                {error && (
                  <Button type="button" onClick={() => read(report.run_id)}>
                    重新读取
                  </Button>
                )}
                {!waiting(report) && (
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
                      disabled={busy}
                      onClick={() => launch(report.run_id)}
                    >
                      按原输入复现
                    </Button>
                  </>
                )}
              </>
            )}
            {report && scenario && (
              <>
                <strong>{cases.find((c) => c.code === scenario)?.title}</strong>
                {!report.evidence?.length && <p>没有可核实的过程记录</p>}
                {report.evidence?.map((f, i) => (
                  <details key={offset + i}>
                    <summary>
                      {time(f.at)} · {f.state}
                    </summary>
                    <small>
                      Bid {f.quote.bid} · Ask {f.quote.ask}
                    </small>
                    <small>{f.actions.map((a) => a.action).join(" · ")}</small>
                    {f.orders.map((o, j) => (
                      <p key={j}>
                        #{o.ticket} · {o.status} · {o.lots} 手<br />
                        {o.open_price} · SL {o.sl} · TP {o.tp || "—"}
                        {o.close_price && " · 平 " + o.close_price}
                      </p>
                    ))}
                  </details>
                ))}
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
