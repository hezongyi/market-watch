import { decimalUnits, fixedUnits } from "../decimalMath";
import { displayTime } from "../displayTime";
import { fresh, distanceSize, distanceUnit } from "./directOpenSizing";
import { decimalPlaces, displayDecimal, price } from "./format";
import { ruleAction, ruleCondition, targetR, waitingRules } from "./PlanOverview";
import { managedAction } from "./planPresentation";
import { watchTotals } from "./watchMath";
import type { Level } from "./chartData";
import type { Account, Plan, RuleFact, WatchOrder } from "./trading";

type Focus = {
  title: string;
  lines: string[];
  state?: string;
  rule?: RuleFact;
  progress?: { value: number; goal: number; protectedNow: boolean };
};
const unique = (values: string[]) => [...new Set(values.map(price))];
const positive = (rows: WatchOrder[], field: "sl" | "tp") =>
  unique(rows.filter((o) => +o[field] > 0).map((o) => o[field]));
function totalLots(values: string[]) {
  const units = values.map((v) => decimalUnits(v, 10));
  if (!units.length || units.some((v) => v == null || v <= 0n)) return;
  return displayDecimal(
    fixedUnits(
      units.reduce<bigint>((n, v) => n + v!, 0n),
      10,
    ),
    2,
  );
}
function actionGroups(plan: Plan, positions: WatchOrder[], live: boolean, now: number) {
  const groups = new Map<string, RuleFact[]>();
  const pending = waitingRules(plan);
  const byTicket = new Map(positions.map((o) => [o.ticket, o]));
  for (const r of pending) {
    const step = plan.approved_spec?.steps.find((x) => x.id === r.step_id);
    // A group instruction can have many targets. Count its confirmed scope once.
    const key = JSON.stringify([
      r.module,
      r.label,
      r.state,
      r.defensive,
      r.reason,
      r.side,
      ruleCondition(r),
      r.trigger_kind,
      r.exit_condition,
      step?.intent.sl_policy,
      step?.intent.sl,
      step?.intent.tp,
      targetR(r, plan),
      r.portion || r.targets || step?.targets || r.module === "add" ? r.step_id : null,
    ]);
    const group = groups.get(key) ?? [];
    group.push(r);
    groups.set(key, group);
  }
  return [...groups.values()].map((rows) => {
    const r = rows[0];
    const tickets = new Set(rows.map((x) => x.ticket));
    const distinct = tickets.size === rows.length && rows.every((x) => byTicket.has(x.ticket ?? ""));
    const all = distinct && positions.length === rows.length;
    const grouped =
      rows.length === 1 &&
      (!!r.targets?.length || !!plan.approved_spec?.steps.find((st) => st.id === r.step_id)?.targets?.length);
    const sum =
      !grouped &&
      distinct &&
      rows.every(
        (x) =>
          x.module === "exit" &&
          !x.targets &&
          !x.quantity_issue &&
          x.close_lots &&
          Number(x.close_lots) <= Number(byTicket.get(x.ticket ?? "")?.lots),
      )
        ? totalLots(rows.map((x) => x.close_lots!))
        : undefined;
    const action = ruleAction(r, plan);
    const whole =
      !grouped &&
      all &&
      rows.every((x) => x.module === "exit") &&
      rows.every((x) => plan.approved_spec?.steps.find((st) => st.id === x.step_id)?.intent.close_remaining);
    const title = whole
      ? "全部平仓 " + totalLots(positions.map((o) => o.lots)) + " 手"
      : sum
        ? "平仓 " + sum + " 手"
        : rows.length === 1
          ? action
          : ["保本", "移至保本"].includes(action) && all
            ? "全仓移至保本"
            : rows.every((x) => ruleAction(x, plan) === action) && r.module === "protection"
              ? rows.length + " 笔 · " + action
              : rows.length + " 项" + (r.module === "exit" ? "平仓" : "管理") + "规则";
    const valid =
      live &&
      rows.every(
        (x) =>
          x.state === "waiting" &&
          x.observed_at &&
          now >= x.observed_at &&
          now - x.observed_at <= 15000 &&
          Number(x.quote) > 0,
      );
    const quote =
      valid && unique(rows.map((x) => x.quote!)).length === 1
        ? displayDecimal(r.quote!, r.price_places ?? 0)
        : undefined;
    const goal = targetR(r, plan);
    const sameRisk =
      !grouped &&
      all &&
      !plan.workflow?.pending &&
      !r.targets?.length &&
      Number(r.initial_sl) > 0 &&
      +r.entry !== Number(r.initial_sl) &&
      rows.every(
        (x) =>
          +x.entry === +r.entry &&
          Number(x.initial_sl) === Number(r.initial_sl) &&
          targetR(x, plan) === goal &&
          x.progress_r != null &&
          Number.isFinite(+x.progress_r) &&
          Number(x.progress_r) === Number(r.progress_r),
      );
    const progress =
      quote && goal > 0 && sameRisk
        ? {
            goal,
            value: Number(r.progress_r),
            protectedNow: positions.every(
              (o) => +o.sl > 0 && (Number(o.sl) - Number(o.open_price)) * (o.order_type === "buy" ? 1 : -1) >= 0,
            ),
          }
        : undefined;
    return {
      title,
      side: r.side,
      condition: ruleCondition(r),
      quote,
      progress,
      rule: rows.length === 1 ? r : undefined,
      level: r.comparison && Number(r.level) > 0 ? Number(r.level) : undefined,
    };
  });
}

export function planNext(account: Account, plan: Plan, cached: boolean, now: number) {
  const w = plan.workflow,
    rows = w?.watch_orders ?? [];
  const positions = rows.filter((o) => o.status === "position"),
    pending = rows.filter((o) => o.status === "pending");
  const step =
    plan.approved_spec?.steps.find((x) => x.module === "entry") ??
    plan.approved_spec?.steps.find((x) => x.intent.action === "open");
  const symbol = rows[0]?.symbol ?? step?.intent.symbol ?? "";
  const tick = account.snapshot.instruments?.find((x) => x.symbol === symbol)?.tick_size;
  const digits = tick ? decimalPlaces(tick) : Math.max(0, ...rows.map((o) => decimalPlaces(o.open_price)));
  const held = watchTotals(positions, digits),
    orders = watchTotals(pending, digits);
  const checked = w?.watch_verified_at;
  const live =
    !cached &&
    !w?.reconnecting &&
    w?.freshness !== "stale" &&
    !w?.position_conflict &&
    (!rows.length || !!(w?.watch_reliable && checked && now >= checked && now - checked < 15000));
  const progress = plan.entry_progress ?? w?.touch_progress;
  const quote = account.snapshot.quotes?.[symbol];
  const px = (v: string) => displayDecimal(v, digits);
  const buying =
    (positions[0] ?? pending[0])?.order_type.startsWith("buy") ?? step?.intent.order_type?.startsWith("buy");
  const side = positions.length ? (buying ? "Bid" : "Ask") : buying ? "Ask" : "Bid";
  const raw = side === "Ask" ? quote?.ask : quote?.bid;
  const current = live && fresh(quote, now) && Number(raw) > 0 ? raw : undefined;
  const levels: Level[] = [];
  function level(label: string, value: number, color = "accent") {
    if (value > 0 && Number.isFinite(value) && !levels.some((l) => l.label === label && l.price === value))
      levels.push({ label, price: value, color });
  }
  const stops = positive(positions.length ? positions : pending, "sl"),
    takes = positive(positions, "tp");
  const missing = rows.filter((o) => !(Number(o.sl) > 0));
  const atCost = !!held && positions.every((o) => +o.sl === +o.open_price);
  const attention = w?.group === "processing";
  const waiting = ["QUOTE_STALE", "FX_QUOTE_STALE", "MARKET_CLOSED"].includes(w?.reason_code ?? "");
  const groups = attention ? [] : actionGroups(plan, positions, live && !waiting, now);
  const target = w?.touch_update?.target?.price ?? plan.watch?.target?.price;
  const working = !!(
    plan.broker_review?.unresolved_commands?.length ||
    plan.watch?.cancelling ||
    plan.watch?.reprice_id ||
    w?.in_flight?.length ||
    Number(w?.in_flight_lots) > 0 ||
    progress?.awaiting_snapshot ||
    Number(progress?.unknown) > 0 ||
    ["queued", "receipt", "unknown"].includes(w?.phase ?? "") ||
    account.unknown_commands?.some((x) => x.plan_id === plan.id)
  );
  const mismatch =
    !!w &&
    ((w.positions != null && w.positions !== positions.length) ||
      (w.pending != null && w.pending !== pending.length));
  const comparable =
    !mismatch &&
    !w?.position_conflict &&
    rows.every((o) => o.symbol === symbol && o.order_type.split("_")[0] === (buying ? "buy" : "sell")) &&
    positions.length + pending.length === rows.length &&
    (!positions.length || !!held) &&
    (!pending.length || !!orders) &&
    new Set(rows.map((o) => o.ticket)).size === rows.length;
  const prices = unique(pending.map((o) => o.open_price));
  const partial = !!held && !!orders;
  function focus(): Focus {
    if (mismatch || w?.position_conflict)
      return { state: "待核对", title: "核对券商记录", lines: ["计划与券商记录不一致"] };
    if (!comparable)
      return { title: "逐票核对持仓与挂单", lines: ["品种、方向或数量不同，查看券商记录"], state: "待核对" };
    if (working) {
      const change = plan.watch?.cancelling || plan.watch?.reprice_id;
      return {
        state: "待核对",
        title: change ? "核对挂单撤换结果" : "核对交易结果",
        lines: [change && target ? "目标 " + px(target) + " · 原挂单仍可能成交" : "等待券商回执，勿重复提交"],
      };
    }
    if (missing.length)
      return {
        title: "核对 " + (totalLots(missing.map((x) => x.lots)) ?? "—") + " 手止损",
        state: "需要处理",
        lines: [missing.length + " 票未设置止损 · 查看逐票明细"],
      };
    if (attention)
      return {
        state: "需要处理",
        title: held ? "核对持仓管理" : orders ? "核对挂单状态" : "核对入场结果",
        lines: [],
      };
    if (plan.rules?.some((x) => x.quantity_issue || ["unknown", "interrupted", "unverified"].includes(x.state)))
      return { title: "核对管理规则", state: "待核对", lines: ["请查看规则和执行记录"] };
    if (held) {
      if (!waiting && (w?.interruption || ["recovering", "reconnecting", "unstable"].includes(w?.phase ?? "")))
        return { title: "等待恢复值守", lines: ["按上次核实的持仓显示"] };
      if (waiting && !groups.length)
        return { title: managedAction(plan) || "等待核验管理条件", lines: ["收到有效报价后自动核验"] };
      if (groups.length === 1) {
        const a = groups[0];
        return {
          title: a.title,
          lines: [a.condition + (a.quote ? "  当前 " + a.quote : "")],
          progress: a.progress,
          rule: a.rule,
        };
      }
      if (groups.length > 1)
        return {
          title: "同时值守 " + groups.length + " 项规则",
          lines: groups.map((a) => a.condition + " · " + a.title),
        };
      const next = managedAction(plan);
      if (next) return { title: next, lines: [] };
      if (w?.next?.some((x) => x.reason)) return { title: "核对待执行规则", lines: ["查看计划规则和执行记录"] };
      if (partial)
        return {
          title: "保护 " + held.lots + " 手持仓",
          state: "持续值守",
          lines: ["已成交 " + positions.length + " 票"],
        };
      if (
        plan.managed_positions?.some((m) =>
          ["waiting", "candidate", "sent"].includes(m.original_fill_guard?.status ?? ""),
        )
      )
        return { title: "核对成交柱保护", lines: ["按成交柱规则检查止损"] };
      const currentText = current ? "  当前 " + side + " " + px(current) : "";
      if (takes.length)
        return {
          title: "等待止盈或止损",
          state: "持续值守",
          lines: [
            "止盈 " +
              (takes.length === 1 && held.tp.count === positions.length ? px(takes[0]) : "逐笔查看") +
              " · 止损 " +
              (stops.length === 1 ? px(stops[0]) : "分层查看"),
          ],
        };
      return {
        state: "持续值守",
        title: atCost ? "保本保护中" : stops.length > 1 ? "分层止损保护中" : "固定止损保护中",
        lines: [
          (atCost
            ? "止损已移至入场价"
            : stops.length > 1
              ? stops.length + " 个止损价位"
              : "有效止损 " + px(stops[0])) + currentText,
        ],
      };
    }
    if (orders) {
      if (progress?.triggered) return { title: "核对剩余挂单", lines: ["入场已触发，余挂仍可能成交"] };
      const kind = pending[0].order_type;
      if (!pending.every((o) => o.order_type === kind) || !["_limit", "_stop"].some((k) => kind.endsWith(k)))
        return { title: "等待分组挂单成交", lines: ["逐票查看挂单条件"] };
      const above = buying !== kind.endsWith("_limit");
      const delta =
        current && prices.length === 1
          ? ((+prices[0] - Number(current)) * (above ? 1 : -1)) / distanceSize(symbol)
          : undefined;
      return {
        title: (buying ? "买入 " : "卖出 ") + orders.lots + " 手",
        lines: prices.map(
          (p) =>
            side +
            (above ? " ≥ " : " ≤ ") +
            px(p) +
            (delta == null
              ? ""
              : delta <= 0
                ? "  到价待核对"
                : "  还差 " + Number(delta.toFixed(1)) + " " + distanceUnit(symbol)),
        ),
      };
    }
    return {
      title: progress?.triggered
        ? "核对入场结果"
        : plan.supervision?.next_action || plan.watch?.next || "等待挂单条件",
      lines: [target ? "目标 " + px(target) + " · 尚无已核实挂单" : "尚无已核实挂单"],
    };
  }
  const action = focus();

  if (partial && comparable)
    action.lines.push(
      (w?.phase === "managed" && !plan.watch_protection && !progress?.triggered ? "在场挂单 " : "余挂 ") +
        pending.length +
        " 票 · " +
        orders!.lots +
        " 手，仍可能成交" +
        (plan.watch_protection ? "，不补挂、不滚动" : ""),
    );
  if ((working || !comparable) && missing.length) action.lines.push(missing.length + " 票缺止损，请核对");
  if (plan.state === "paused_entries" && !attention) action.lines.push("新增入场已暂停");
  const due = w?.touch_update?.next_due_at ?? plan.watch?.next_at;
  if (!attention && !held && due && live && !progress?.triggered && due > now)
    action.lines.push("下次复核 " + displayTime(due, true));
  if (w?.touch_update?.overdue_since && !["MARKET_CLOSED", "OPENING_WAIT"].includes(w.reason_code ?? ""))
    action.lines.push(pending.length ? "等待更新，原挂单仍可能成交" : "等待更新挂单目标");
  if (comparable) {
    const ruleQuote = groups.length === 1 && groups[0].side === side && groups[0].quote;
    if (ruleQuote) level(side, +ruleQuote, "text");
    else if (current) level(side, +current, "text");
    if (!working && !attention)
      groups.forEach((a, i) => {
        if (a.level)
          level(groups.length > 1 ? "触发" + (i + 1) : a.title.includes("平仓") ? "平仓" : "触发", a.level);
      });
    prices.forEach((p, i) => level(prices.length > 1 ? "挂" + (i + 1) : "已挂", +p));
    if (!attention && !held && target && !prices.includes(price(target))) level("目标", +target, "muted");
    stops.forEach((p, i) =>
      level(
        stops.length > 1 ? "止损" + (i + 1) : missing.length ? "止损*" : atCost ? "保本" : "止损",
        +p,
        atCost ? "up" : "down",
      ),
    );
    if (held && !atCost)
      level(unique(positions.map((o) => o.open_price)).length > 1 ? "均价" : "入场", +held.entry.value, "muted");
    takes.forEach((p, i) => level(takes.length > 1 ? "止盈" + (i + 1) : "止盈", +p, "up"));
  }
  return {
    action,
    held,
    orders,
    positions,
    pending,
    levels,
    step,
    symbol,
    tick,
    digits,
    live,
    stops,
    comparable,
    working,
  };
}
