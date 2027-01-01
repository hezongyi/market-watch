import { useEffect, useState, useRef, useMemo } from "react";
import { useNavigate } from "react-router-dom";
import { errorMessage } from "../../api";
import {
  trading,
  type Account,
  type TradingSession,
  type Order,
  type Plan,
  type CaptureSource,
  type ExitLinePoint,
} from "../trading/trading";
import { contractFor } from "../trading/chartDraft";
import { selectableBar } from "../trading/chartData";
import { readOrderPages } from "../trading/usePnlOrders";
import { TradingOrderFacts } from "../trading/TradingOrderList";
import { planPath } from "../trading/planRoute";
import MobileSheet from "../MobileSheet";
import { Button } from "../components/ui/button";
import type { Level } from "./Surface";
import { source, type Drawing, type Page } from "./model";

type Item = {
  order?: Order;
  label: string;
  detail: string;
  price?: number;
  plan?: string;
  color: string;
  line?: ExitLinePoint[];
};
const modules: Record<string, string> = {
  entry: "入场",
  exit: "平仓",
  add: "加仓",
  protection: "保护",
};
function matches(a: CaptureSource, b: CaptureSource) {
  return (
    a.composite_id === b.composite_id &&
    a.revision_id === b.revision_id &&
    a.calendar === b.calendar
  );
}
export function tradeItems(
  orders: Order[],
  plans: Plan[],
  symbol: string,
  src: CaptureSource,
  frame: string,
  now: number,
) {
  const items: Item[] = [];
  const positions = orders.filter(
    (o) => o.symbol === symbol && o.status === "position",
  );
  for (const side of ["buy", "sell"]) {
    const group = positions.filter((o) => o.order_type === side);
    const lots = group.reduce((n, o) => n + Number(o.lots), 0);
    if (lots > 0)
      items.push({
        label: (side === "buy" ? "多" : "空") + "均价",
        price:
          group.reduce((n, o) => n + Number(o.open_price) * Number(o.lots), 0) /
          lots,
        color: "#2186c7",
        detail: group.length + " 笔 · " + Number(lots.toFixed(8)) + " 手",
      });
  }
  for (const o of orders) {
    if (o.symbol !== symbol || !["position", "pending"].includes(o.status))
      continue;
    const detail = "#" + o.ticket + " · " + o.lots + " 手";
    items.push({
      order: o,
      label:
        (o.status === "pending" ? "挂单" : "持仓") +
        (o.order_type.startsWith("buy") ? "多" : "空"),
      detail,
      price: +o.open_price,
      color: "#367bb8",
    });
    if (+o.sl > 0)
      items.push({
        order: o,
        label: "券商止损",
        price: +o.sl,
        color: "#d74e60",
        detail,
      });
    if (+o.tp > 0)
      items.push({
        order: o,
        label: "券商止盈",
        price: +o.tp,
        color: "#059d78",
        detail,
      });
  }
  for (const plan of plans) {
    const w = plan.workflow,
      spec =
        plan.approved_spec ??
        (plan.approved_version === plan.version ? plan.spec : undefined);
    if (
      !spec ||
      !w ||
      w.group !== "watching" ||
      w.ended_at ||
      (spec.expires_at && spec.expires_at <= now) ||
      ![
        spec.management_rules?.symbol,
        spec.attached?.symbol,
        ...spec.steps.map((s) => s.intent.symbol),
      ].includes(symbol)
    )
      continue;
    const base = { color: "#b67e24", plan: plan.id };
    for (const n of w.next) {
      const step = spec.steps.find((s) => s.id === n.step_id);
      const m =
        n.module ??
        step?.module ??
        (n.action === "close"
          ? "exit"
          : n.action === "modify"
            ? "protection"
            : n.action === "open"
              ? "entry"
              : "");
      if (
        (n.deadline && n.deadline <= now) ||
        (step && step.intent.symbol !== symbol)
      )
        continue;
      if (
        m === "entry" &&
        (w.entry_cancelled ||
          (spec.entry_deadline && spec.entry_deadline <= now))
      )
        continue;
      if (m === "add" && spec.add_deadline && spec.add_deadline <= now)
        continue;
      const c = step?.condition ?? n.condition;
      const trigger = step?.condition?.managed_exit;
      const data =
        step?.condition?.signal ??
        step?.condition?.capture ??
        trigger?.candle ??
        step?.condition?.market;
      if (data && !matches(data, src)) continue;
      const label = "计划" + (modules[m] || "条件");
      const types: Record<string, string> = {
        at_or_above: "达到或高于",
        at_or_below: "达到或低于",
        scale_v1: "按加仓规则",
        boundary_v1: "边界确认",
        immediate: "立即",
        protection_v1: "按保护规则",
        drawdown_r: "盈利回撤",
        line_close: "收盘确认",
        line_touch: "触线",
      };
      const condition =
        c?.source === "mt4_r_v1"
          ? c.threshold + "R"
          : types[c?.kind || ""] || "动态条件";
      const amount = n.lots || n.remaining;
      const detail = [
        spec.title,
        condition,
        data && "timeframe" in data ? String(data.timeframe) : null,
        n.fraction ||
          (n.close_remaining
            ? "平余仓"
            : amount
              ? amount + " 手"
              : n.count
                ? n.count + " 笔"
                : null),
      ]
        .filter(Boolean)
        .join(" · ");
      const fixed =
        c?.source === "mt4_exit_v1" &&
        ["at_or_above", "at_or_below"].includes(c.kind || "")
          ? c.threshold
          : undefined;
      const pending =
        m === "entry" && !step?.condition?.signal && !step?.condition?.capture
          ? step?.intent.price
          : undefined;
      const price = Number(n.trigger_price || fixed || pending);
      const points = step?.condition?.signal?.points ?? trigger?.points;
      const line =
        data &&
        "timeframe" in data &&
        data.timeframe === frame &&
        points?.length === 2
          ? points
          : undefined;
      items.push({
        ...base,
        label,
        detail,
        price: price > 0 ? price : undefined,
        line,
      });
    }
  }
  return items;
}

async function readLayer(id: string, signal: AbortSignal) {
  const account = await trading.state(id, "plan_offset", 0, signal);
  if (account.id !== id || account.identity.environment === "archived")
    throw Error("账户不可用");
  const group = account.page?.group_cursors ? "watching" : undefined;
  let cursor = group
    ? account.page?.group_cursors?.watching
    : account.page?.cursor;
  const seen = new Set<string>();
  while (cursor) {
    if (seen.has(cursor)) throw Error("计划分页重复");
    seen.add(cursor);
    const next = await trading.workflowPage(id, cursor, signal, group);
    if (next.page.snapshot !== account.page?.snapshot)
      throw Error("计划已更新，正在重新读取");
    account.plans.push(...next.plans);
    cursor = next.page.cursor;
  }
  let offset = account.page?.next_plan_offset;
  while (offset != null) {
    const next = await trading.planPage(id, offset, signal);
    if (
      next.account_id !== id ||
      (next.page.next_plan_offset != null &&
        next.page.next_plan_offset <= offset)
    )
      throw Error("计划分页不可用");
    account.plans.push(...next.plans);
    offset = next.page.next_plan_offset;
  }
  const ids = new Set(account.plans.map((p) => p.id));
  if (
    ids.size !== account.plans.length ||
    account.plans.some((p) => p.account_id && p.account_id !== id)
  )
    throw Error("计划快照不一致");
  if (
    account.page?.next_order_offset != null ||
    account.page?.orders_total != null
  )
    account.snapshot.orders = await readOrderPages(account, signal,trading);
  return account;
}
export function useChartTrading(
  session: TradingSession,
  symbol: string,
  page: Page | undefined,
  frame: string,
  active: boolean,
  digits: number,
  changeSource: (ticker: string) => void,
) {
  const navigate = useNavigate();
  const [enabled, enable] = useState(false);
  const [panel, show] = useState<"layers" | "draft">();
  const [ticket, inspect] = useState<string>();
  const [points, pick] = useState<ExitLinePoint[]>([]);
  const [accounts, setAccounts] = useState<Account[]>([]);
  const [id, select] = useState("");
  const [data, set] = useState<Account>();
  const [error, fail] = useState("");
  const [side, direction] = useState<"buy" | "sell">();
  const sent = useRef(false);
  const [attempt, retry] = useState(0);
  const load = active && (enabled || !!panel);
  const previous = useRef(session.selected);
  useEffect(() => {
    if (active && session.selected !== previous.current) {
      set(undefined);
      select("");
      enable(false);
      show(undefined);
      setAccounts([]);
      previous.current = session.selected;
    }
  }, [session.selected, active]);
  useEffect(() => {
    if (!load) {
      set(undefined);
      return;
    }
    const controller = new AbortController(),
      signal = controller.signal;
    let timer: number;
    async function refresh() {
      try {
        if (!id) {
          const list = (await trading.summary(signal)).items.filter(
            (a) => a.identity.environment !== "archived",
          );
          if (signal.aborted) return;
          setAccounts(list);
          if (!list.length) throw Error("暂无交易账户");
          return;
        }
        const result = await readLayer(id, signal);
        if (!signal.aborted) {
          set(result);
          fail("");
        }
      } catch (e) {
        if (!signal.aborted) {
          if (
            [401, 403, 404].includes(Number((e as { status?: number }).status))
          ) {
            setAccounts([]);
            inspect(undefined);
            select("");
            enable(false);
            direction(undefined);
            pick([]);
            show(undefined);
          }
          set(undefined);
          fail(errorMessage(e));
        }
      } finally {
        if (!signal.aborted && enabled && id)
          timer = window.setTimeout(refresh, 12000);
      }
    }
    fail("");
    void refresh();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [load, id, attempt, enabled, session, symbol]);
  useEffect(() => {
    if (!active) {
      inspect(undefined);
      show(undefined);
      sent.current = false;
    }
  }, [active]);
  useEffect(() => {
    select("");
    enable(false);
    set(undefined);
    setAccounts([]);
  }, [session]);
  const account = load && data?.id === id ? data : undefined;
  const orders = account?.snapshot.orders;
  const code = page?.symbol || "";
  const src = {
    composite_id: page?.composite_id || "",
    revision_id: page?.revision_id || "",
    calendar: page?.calendar || "",
  };
  let problem = error;
  let contract: ReturnType<typeof contractFor> | undefined;
  if (account && page)
    try {
      if (source(symbol, frame).instrument !== src.composite_id)
        throw Error("图表来源已变化");
      contract = contractFor(account, src, code, page.basis || "");
    } catch (e) {
      problem = errorMessage(e);
    }
  const stale =
    !account?.snapshot.captured_at ||
    Date.now() - account.snapshot.captured_at > 60000;
  const complete = !!orders && account?.snapshot.complete !== false;
  const items = useMemo(
    () =>
      account && !problem && complete
        ? tradeItems(
            orders,
            account.plans,
            code,
            src,
            frame,
            Date.now(),
          ).filter((i) => !stale || !i.label.endsWith("均价"))
        : [],
    [
      account,
      orders,
      problem,
      complete,
      stale,
      code,
      frame,
      src.revision_id,
      src.composite_id,
      src.calendar,
    ],
  );
  const levels: Level[] = [],
    lines: Drawing[] = [];
  if (enabled) {
    const grouped = new Map<string, Item[]>();
    for (const item of items) {
      if (item.line)
        lines.push({
          id: item.plan + item.label,
          points: item.line,
          original: [],
          binding: "plan",
        });
      if (!item.price) continue;
      if (item.label.endsWith("均价") && item.detail.startsWith("1 笔"))
        continue;
      const key = Number(item.price).toFixed(digits) + "/" + !!item.plan;
      grouped.set(key, [...(grouped.get(key) || []), item]);
    }
    for (const group of grouped.values()) {
      const item = group[0];
      levels.push({
        price: item.price!,
        label:
          item.label +
          (group.length > 1
            ? " ×" + group.length
            : " " + item.detail.split(" · ").at(-1)),
        color: stale ? "#878e99" : item.color,
        dashed: !!item.plan,
        open: () => show("layers"),
      });
    }
  }
  const bars = points
    .map((pt) => page?.bars.find((b) => b.start === pt.start))
    .filter((b) => !!b);
  const valid = bars.length === points.length && bars.every(selectableBar);
  function confirm() {
    if (
      !account ||
      !contract?.tick_size ||
      !valid ||
      !side ||
      sent.current ||
      problem ||
      !page
    )
      return;
    sent.current = true;
    const token = crypto.randomUUID();
    session.chartIntent = structuredClone({
      token,
      accountId: id,
      source: src,
      basis: page.basis!,
      frame,
      symbol: code,
      side,
      points,
      bars,
      contract: contract.version,
      tick: contract.tick_size,
    });
    show(undefined);
    navigate("/trading", { state: { draftToken: token } });
  }
  const order =
    complete && !problem
      ? orders.find((o) => o.ticket === ticket && o.symbol === code)
      : undefined;
  const alternative =
    account?.exit_sources?.[code] ?? account?.capture_sources?.[code];
  const title = panel === "draft" ? "用于新建计划" : "交易图层";
  return {
    lines,
    levels,
    enabled,
    badge: account
      ? (account.identity.environment === "demo" ? "模拟" : "实盘") +
        " · " +
        account.identity.login +
        (problem ? " · 核对来源" : stale ? " · 上次快照" : "")
      : "交易图层 · 等待更新",
    layers: () => show("layers"),
    draft: (v: ExitLinePoint[]) => {
      sent.current = false;
      direction(undefined);
      pick(v);
      show("draft");
    },
    sheet:
      order && account && panel ? (
        <MobileSheet title="订单详情" close={() => inspect(undefined)}>
          <TradingOrderFacts
            order={order}
            currency={account.identity.currency}
            snapshot={account.snapshot}
            verified={!stale}
          />
        </MobileSheet>
      ) : (
        panel && (
          <MobileSheet title={title} close={() => show(undefined)}>
            <div className="lc-list">
              {id && (
                <button
                  className="lc-row"
                  onClick={() => {
                    setAccounts([]);
                    inspect(undefined);
                    select("");
                    set(undefined);
                    direction(undefined);
                  }}
                >
                  {account
                    ? account.identity.broker + " · " + account.identity.login
                    : "交易账户"}{" "}
                  · 切换账户
                </button>
              )}
              {!id &&
                accounts.map((a) => (
                  <button
                    className="lc-row"
                    key={a.id}
                    onClick={() => select(a.id)}
                  >
                    {a.identity.broker} · {a.identity.login} ·{" "}
                    {a.identity.environment === "demo" ? "模拟" : "实盘"}
                  </button>
                ))}
              {problem &&
                alternative &&
                !alternative.composite_id.startsWith("mt4-btc:") &&
                alternative.composite_id !== src.composite_id && (
                  <Button
                    variant="outline"
                    onClick={() => {
                      show(undefined);
                      changeSource("MWC:" + alternative.composite_id);
                    }}
                  >
                    切换到账户绑定的 {code} 行情
                  </Button>
                )}
              {problem ? (
                <Button variant="ghost" onClick={() => retry((n) => n + 1)}>
                  {problem} · 重试
                </Button>
              ) : !account && (!accounts.length || id) ? (
                <p>读取账户…</p>
              ) : null}
              {panel === "draft" && account && !problem && (
                <>
                  <p>
                    {code} · {frame} ·{" "}
                    {points.map((pt) => pt.price).join(" → ")}
                  </p>
                  {!valid ? (
                    <p>请选择已确认且无冲突的 K 线</p>
                  ) : (
                    <>
                      <div className="lc-tools">
                        {(["buy", "sell"] as const).map((s) => (
                          <Button
                            key={s}
                            variant={side === s ? "default" : "outline"}
                            onClick={() => direction(s)}
                          >
                            {s === "buy" ? "做多" : "做空"}
                          </Button>
                        ))}
                      </div>
                      <Button disabled={!side} onClick={confirm}>
                        复制到新计划草稿
                      </Button>
                    </>
                  )}
                </>
              )}
              {panel === "layers" && (
                <>
                  {(enabled || (account && !problem)) && (
                    <Button
                      variant="outline"
                      onClick={() => {
                        enable(!enabled);
                        show(undefined);
                      }}
                    >
                      {enabled ? "关闭交易图层" : "显示持仓、挂单和计划"}
                    </Button>
                  )}
                  {enabled && account && !problem && (
                    <>
                      <small>
                        {!complete
                          ? "正在核对订单"
                          : stale
                            ? "上次快照 · 等待更新"
                            : items.length
                              ? "实线为券商数据，虚线为计划条件"
                              : "该品种暂无持仓、挂单或值守目标"}
                      </small>
                      {items.map((item, i) => (
                        <button
                          className="lc-row"
                          key={i}
                          onClick={() => {
                            if (item.order) inspect(item.order.ticket);
                            else if (item.plan) {
                              show(undefined);
                              navigate(planPath(id, item.plan));
                            }
                          }}
                        >
                          <span className="lc-grow">
                            {item.label} {item.price?.toFixed(digits)}
                            <small>{item.detail}</small>
                          </span>
                          {(item.plan || item.order) && "详情"}
                        </button>
                      ))}
                    </>
                  )}
                </>
              )}
            </div>
          </MobileSheet>
        )
      ),
  };
}
