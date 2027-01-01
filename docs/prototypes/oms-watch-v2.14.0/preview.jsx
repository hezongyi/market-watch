import { decimalUnits, fixedUnits } from "../../../web/src/mobile/decimalMath";
import { PlanModule } from "../../../web/src/mobile/trading/PlanModules";
import TradingDisclosure from "../../../web/src/mobile/trading/TradingDisclosure";
import { ToggleGroup, ToggleGroupItem } from "../../../web/src/mobile/components/ui/toggle-group";
import * as Shared from "./shared";
import { useState, useLayoutEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  X,
  UserRoundCheck,
  SquarePen,
  CircleMinus,
  ArrowDownRight,
  ArrowUpRight,
  Pencil,
  Bell,
  CircleHelp,
  RefreshCw,
  ArrowRight,
  ChevronRight,
  ChevronDown,
  Check,
  Clock3,
  ShieldCheck,
  TriangleAlert,
  Plus,
  Radio,
  Sun,
  Moon,
  Type,
  ChartNoAxesCombined,
  Layers,
  ClipboardCheck,
  RotateCcw,
  Play,
  ScanLine,
  History,
  WifiOff,
  Waypoints,
} from "lucide-react";
import { splitLots } from "../../../web/src/mobile/trading/lotAllocation";

const version = "MW-v2.14.0-OMS-WATCH · R6";
const scenes = [
  ["list", "计划总览", Layers],
  ["edit", "新建计划", Plus],
  ["review", "审阅并启动", ClipboardCheck],
  ["checking", "等待行情核验", Clock3],
  ["waiting", "等待突破", ChartNoAxesCombined],
  ["rolling", "挂单改价中", RefreshCw],
  ["partial", "部分成交", Waypoints],
  ["refused", "拒单与未发", TriangleAlert],
  ["weighted", "多票均价", Layers],
  ["coverage", "部分止盈", ShieldCheck],
  ["missing", "缺少止损", TriangleAlert],
  ["staggered", "挂单异价", Waypoints],
  ["held", "持仓保护", ShieldCheck],
  ["safe", "已移至保本", Check],
  ["offline", "账户断线", WifiOff],
  ["unknown", "回执待核对", TriangleAlert],
  ["missed", "穿线未成交", CircleHelp],
  ["notice", "通知异常", Bell],
  ["closed", "全部平仓", History],
];
const params = new URLSearchParams(location.search);
const usd = (n) => n.toFixed(2) + " USD",
  price = (n) => Number(n).toFixed(5);
const total = (rows) => rows.reduce((a, r) => a + Math.round(+r.lot * 100), 0) / 100;
const volume = (rows) => total(rows).toFixed(2);
const cad = (p) => p.symbol === "USDCAD";
const base = (p) => (cad(p) ? 1.4462 : 1.0625);
const offset = (i) => ([4, 12].includes(i) ? 0 : [4, -2, 2, -3][i % 4]);
const point = (p, i) => base(p) + ((p.buy ? -1 : 1) * ((i - 20) * 5 + offset(i) * 3)) / 1e5;
const projection = (p) => {
  const [a, b] = p.anchors;
  const ticks = (point(p, a) + ((20 - a) * (point(p, b) - point(p, a))) / (b - a)) * 1e5;
  return (p.buy ? Math.ceil(ticks - 1e-7) : Math.floor(ticks + 1e-7)) / 1e5;
};
const target = (p) => p.entry ?? projection(p);
const quote = (p) => base(p) + (p.buy ? -1 : 1) * 0.0013;
const side = (p) => (p.buy ? "Ask" : "Bid");
const due = (p) => ({ H1: "11:00", H4: "12:00", D1: "明日 08:00" })[p.frame];
const sizes = (p) => splitLots(p.lots, p.parts, { lot_min: "0.01", lot_step: "0.01", lot_max: "100" });
function defaults(buy = false, symbol = "EURUSD") {
  const m = base({ symbol }),
    d = buy ? 1 : -1;
  return {
    buy,
    symbol,
    frame: "H1",
    lots: "0.06",
    parts: "3",
    sl: price(m - 0.0025 * d),
    be: price(m + 0.0035 * d),
    tp: price(m + 0.0125 * d),
    protect: false,
    profit: false,
    anchors: [4, 12],
  };
}
const model = defaults();
const risk = (p) =>
  (Math.max(0, (target(p) - Number(p.sl)) * (p.buy ? 1 : -1)) * Number(p.lots) * 100000) /
  (cad(p) ? 1.4462 : 1);
const estimate = (p) => risk(p) + Number(p.lots) * 8;
function issue(p) {
  const ok = (s) => /^\d+(\.\d{1,5})?$/.test(s) && Number(s) > 0;
  const beyond = (a, b) => (p.buy ? +a > +b : +a < +b);
  if (!/^\d+(\.\d{1,2})?$/.test(p.lots) || !sizes(p).length) return "手数按 0.01 递增，份数须为 1 至 10。";
  if (!p.locked && (!ok(p.sl) || !beyond(target(p), p.sl)))
    return "初始止损必须" + (p.buy ? "低于" : "高于") + "预计挂单价。";
  if (!p.entry && !beyond(target(p), quote(p))) return "目标已越过当前报价，请重新核实锚点。";
  if (p.protect && (!ok(p.be) || !beyond(p.be, target(p)))) return "保本触发价须在盈利方向。";
  if (p.profit && (!ok(p.tp) || !beyond(p.tp, p.protect ? p.be : target(p))))
    return "止盈价应在盈利方向，并晚于保本触发。";
  if (estimate(p) > 30.000001) return "含示例费用的风险超过单步上限 30 USD，请调整手数或止损。";
  return "";
}
const titleOf = {
  weighted: "分层保护",
  coverage: "部分设止盈",
  missing: "缺少止损",
  staggered: "分票改价中",
  checking: "等待行情核验",
  sending: "待券商确认",
  waiting: "等待突破",
  rolling: "挂单改价中",
  partial: "部分成交",
  remainder: "持仓已平 · 仍有挂单",
  held: "持仓管理",
  safe: "已移至保本",
  offline: "正在重连",
  unknown: "止损待核对",
  missed: "穿线未成交",
  closed: "已结束",
  cancelled: "已撤销",
  refused: "部分未挂出",
  late: "逐票保护",
};

function record(p, stage, msg, at = null, approval = null) {
  const minute = at ?? Math.max(605, (p.events.at(-1)?.minute ?? 538) + 1);
  return { ...p, stage, events: [...p.events, { minute, msg, approval }] };
}
const rowsFor = (p, state) =>
  sizes(p).map((lot, i) => ({
    no: i + 1,
    initialSL: p.sl,
    revision: p.revision ?? 1,
    lot,
    state,
    protect: p.protect,
    be: p.be,
    entry: target(p),
    sl: p.sl,
    tp: p.profit ? p.tp : null,
  }));
function fixture(stage, p = { ...model, protect: true }) {
  // Existing broker snapshots exercise aggregation without adding a layering option to new plans.
  if (["weighted", "coverage", "missing", "staggered"].includes(stage)) {
    const pending = stage === "staggered";
    const base = fixture(pending ? "waiting" : "held", { ...model, lots: "0.10" });
    const tickets = base.tickets.map((t, i) => ({
      ...t,
      lot: ["0.03", "0.03", "0.04"][i],
      entry: pending ? [1.0627, 1.0625, 1.0625][i] : [1.0625, 1.0624, 1.0623][i],
      sl: stage === "missing" && i === 1 ? null : !pending && !i ? "1.06250" : "1.06500",
      safe: !pending && !i,
      tp: pending || (stage === "coverage" && i === 2) ? null : ["1.06000", "1.05900", "1.05800"][i],
    }));
    const msg = {
      weighted: "逐票核实分层止损和止盈",
      coverage: "两票已设止盈，第三票未设",
      missing: "第二票缺少止损，请核对",
      staggered: "两票已改价，第一票仍按原价挂出",
    }[stage];
    const events = base.events.filter((e) => !pending || !e.msg.includes("换柱复核"));
    return record({ ...base, tickets, events, legacy: !pending }, stage, msg, 605);
  }
  const start = record(
    { ...p, events: [], tickets: [], revision: 1 },
    "sending",
    "计划已批准 · 等待券商确认",
    stage === "sending" ? 605 : 539,
    Shared.approval(p),
  );
  if (stage === "sending") return start;
  if (stage === "checking") return record(start, stage, "缺少 09:00 收盘数据，尚未挂单", 540);
  if (stage === "missed") {
    let q = record(start, stage, "挂单距离不足，券商尚无挂单", 541);
    q = record(q, stage, "09:57 至 10:03 报价记录不完整", 597);
    return record(q, stage, "图表穿线，核对订单历史后未发现成交", 604);
  }
  let q = record(
    { ...start, tickets: rowsFor(p, "pending") },
    "waiting",
    "券商确认 " + sizes(p).length + " 票 GTC 挂单及止损",
    541,
  );
  if (stage === "rolling")
    return record(
      { ...q, tickets: q.tickets.map((t) => ({ ...t, entry: +price(t.entry + 0.0002) })) },
      stage,
      "换柱后提交改价，等待券商确认",
      600,
    );
  if (p.frame === "H1") q = record(q, "waiting", "换柱复核 · 券商已确认 " + price(target(p)), 600);
  if (stage === "waiting") return q;
  const partial = ["partial", "refused"].includes(stage);
  q = record(
    { ...q, tickets: q.tickets.map((t, i) => ({ ...t, state: i && partial ? "pending" : "open" })) },
    partial ? "partial" : "held",
    partial ? "首票成交，已发出余单提醒" : "成交 " + p.lots + " 手，逐票接管",
    602,
  );
  if (stage === "refused")
    return record(
      { ...start, tickets: q.tickets.map((t, i) => ({ ...t, state: ["open", "refused", "unsent"][i] })) },
      stage,
      "第一票已成交，第二票被拒，第三票未派发",
      602,
    );
  if (stage === "offline") return record(q, stage, "账户连接中断，开始自动重连", 604);
  if (stage === "unknown") return record(q, stage, "保本修改已派发，未收到回执", 610);
  if (["safe", "closed"].includes(stage)) q = protect(q, 610);
  if (stage === "closed") {
    q = close(q, "手动平仓", 688);
    // Example EURUSD short, 0.02 lots per ticket, $6 gross less $0.16 fees.
    q.tickets = q.tickets.map((t) => ({ ...t, receipt: { price: "1.05950", ended: "11:28", net: "5.84" } }));
  }
  return q;
}
function protect(p, at) {
  const tickets = p.tickets.map((t) =>
    t.state === "open" && t.protect && !t.safe ? { ...t, sl: price(t.entry), safe: true } : t,
  );
  return record(
    { ...p, tickets },
    tickets.some((t) => t.state === "pending")
      ? "partial"
      : tickets.some((t) => t.state === "open" && !t.safe)
        ? "late"
        : "safe",
    "已核实本次触发票的保本止损",
    at,
  );
}
function close(p, reason, at) {
  const tickets = p.tickets.map((t) => (t.state === "open" ? { ...t, state: "closed" } : t));
  const pending = tickets.some((t) => t.state === "pending");
  return record(
    { ...p, tickets },
    pending ? "remainder" : "closed",
    reason + (pending ? "，仍有挂单，继续值守" : "，已核清全部订单"),
    at,
  );
}
const samples = [
  fixture("waiting", { ...defaults(true, "USDCAD"), lots: "0.05", sl: "1.44340" }),
  fixture("held", { ...model, entry: 1.0619, sl: "1.06420", protect: true }),
  fixture("weighted"),
  fixture("held", { ...model, entry: 1.0577, lots: "0.03", sl: "1.06050" }),
  fixture("safe", {
    ...model,
    entry: 1.0698,
    lots: "0.08",
    parts: "1",
    be: "1.06400",
    sl: "1.07200",
    protect: true,
  }),
];
const scenePlans = (stage) => [
  fixture(stage),
  ...samples.filter((p) => stage !== "weighted" || p.stage !== "weighted"),
];
const ended = (p) => ["closed", "cancelled"].includes(p.stage);
const processing = (p) => ["unknown", "refused", "missing"].includes(p.stage);
// Fixtures use hundredths of a lot and five price decimals. Round only the final quotient.
function average(rows, key) {
  let sum = 0n,
    weight = 0n;
  for (const t of rows) {
    const lots = decimalUnits(t.lot, 2),
      units = decimalUnits(String(t[key]), 5);
    if (!lots || !units) return "待核实";
    sum += lots * units;
    weight += lots;
  }
  return weight ? fixedUnits((sum + weight / 2n) / weight, 5) : "—";
}
function prices(rows) {
  if (!rows.length) return null;
  const targets = rows.filter((t) => t.tp !== null && t.tp !== "0");
  const missing = rows.filter((t) => t.sl === null || t.sl === "0");
  return {
    entry: average(rows, "entry"),
    sl: missing.length ? "缺止损" : average(rows, "sl"),
    tp: average(targets, "tp"),
    gap: missing.length
      ? missing.length + "/" + rows.length + " 票无止损 · " + volume(missing) + " 手"
      : null,
    coverage:
      targets.length && targets.length < rows.length
        ? "止盈覆盖 " + volume(targets) + " / " + volume(rows) + " 手"
        : null,
    actual: rows.every((t) => t.entry === rows[0].entry) ? rows[0].entry : null,
    split: new Set(rows.map((t) => Number(t.sl))).size > 1,
  };
}
function PriceRows({ f, stale }) {
  if (stale || f.unknown) return null;
  return (
    <>
      {[
        ["入场均价", f.position],
        ["挂单均价", f.orders],
      ].map(
        ([label, group]) =>
          group && (
            <div key={label} className="price-group">
              {group.gap && (
                <div className="gap-note">
                  <TriangleAlert size={15} />
                  {group.gap}
                </div>
              )}
              <div className="avgs">
                <span>
                  <small>{label}</small>
                  <b>{group.entry}</b>
                </span>
                <span>
                  <small>止损均价</small>
                  <b className={group.gap ? "amber" : ""}>{group.sl}</b>
                </span>
                <span>
                  <small>止盈均价</small>
                  <b>{group.tp}</b>
                </span>
              </div>
              {group.coverage && <div className="coverage">{group.coverage}</div>}
            </div>
          ),
      )}
    </>
  );
}
function facts(p) {
  const s = p.stage,
    open = p.tickets.filter((t) => t.state === "open"),
    pending = p.tickets.filter((t) => t.state === "pending");
  const safe = open.filter((t) => t.safe).length;
  const stale = s === "offline",
    unknown = s === "unknown",
    wait = s === "waiting",
    partial = s === "partial";
  const differing = new Set(open.map((t) => (t.protect ? t.be : null))).size > 1;
  const position = prices(open),
    orders = prices(pending);
  const entry = (position ?? orders)?.entry;
  const sl = (position ?? orders)?.sl;
  const qty = ended(p)
    ? "余仓 0 手 · 余单 0 票"
    : s === "sending"
      ? "已申请 " + p.lots + " 手 · 未确认"
      : s === "remainder"
        ? "持仓 0 手 · 仍挂 " + volume(pending) + " 手"
        : partial
          ? "已成 " + volume(open) + " 手 · 仍挂 " + volume(pending) + " 手"
          : open.length
            ? (stale ? "上次持仓 " : "持仓 ") + volume(open) + " 手 · " + open.length + " 笔"
            : pending.length
              ? "已挂 " + volume(pending) + " 手 · " + pending.length + " 票"
              : "尚未挂单 · 目标 " + p.lots + " 手";
  const title = s === "held" ? (p.protect ? "等待保本" : "固定止损") : titleOf[s];
  const proof = {
    weighted: "存量持仓 · 按各票实际止损及止盈管理",
    coverage: "仅两票设有止盈",
    missing: "示例票 #70402 未设置止损",
    staggered: "改价尚未完成，各票按实际挂价触发",
    checking: "缺少最近一根 H1 收盘柱",
    sending: "指令已提交，挂单尚未核实",
    rolling: "原挂单仍可能成交",
    waiting: "券商已确认 " + pending.length + " 票挂单及止损",
    held: open.length + " 笔持仓均已核实止损",
    safe: open.length + " 笔止损已移至各自开仓价",
    partial: safe ? "首票已保本，余票仍按原价挂单" : "首票有止损，余单仍可能成交",
    remainder: "已平仓，余单仍可能成交",
    late: safe + " 笔已保本，后成交票独立管理",
    offline: "上次核实于 10:03，当前保护未知",
    unknown: "保本修改回执缺失，当前止损未知",
    missed: "未发现成交，缺少完整 Bid 证据",
    refused: "1 票成交 · 1 票被拒 · 1 票未发",
    closed: "已核对平仓历史，无未决指令",
    cancelled: "撤销已核实，无未决指令",
  }[s];
  const next = {
    weighted: "按原规则逐票执行，均价仅作参考",
    coverage: "止盈仅计已设置的手数",
    missing: "请立即核对 #70402 的券商止损",
    staggered: "原票仍可能成交，等待核实",
    checking: "行情补齐后自动复核，不追市价",
    sending: "等待原指令回执，禁止重复提交",
    waiting: p.frame + " 换柱复核 · " + due(p),
    rolling: "待新回执，改价前仍按原价",
    held: p.protect ? (p.buy ? "Bid ≥ " : "Ask ≤ ") + p.be + " 时移至保本" : "止损固定，不自动移动",
    safe: p.profit ? "等待券商止盈或止损" : "持续管理至全部平仓",
    partial: "保留余单，不补挂、不滚动",
    remainder: "余单继续核对，不重新入场",
    late: "按原授权逐票管理，查看各票保护",
    offline: "自动重连并核对，保本可能延迟",
    unknown: "请核对原指令，系统不会重复发送",
    missed: "等待重新满足，不追市价",
    refused: "核对拒绝原因，已成交仓位继续管理",
    closed: "本次机会已用完，不再入场",
    cancelled: "本次入场已取消",
  }[s];
  return {
    s,
    differing,
    qty,
    title,
    proof,
    next,
    open,
    pending,
    safe,
    entry,
    sl,
    position,
    orders,
    warn: !["weighted", "coverage", "waiting", "held", "safe", "closed", "cancelled"].includes(s),
    stale,
    unknown,
    partial,
    wait,
  };
}
function Pair({ k, children }) {
  return (
    <div className="pair">
      <span>{k}</span>
      <b>{children}</b>
    </div>
  );
}
function Heading({ p }) {
  return (
    <strong>
      {p.symbol} <em className={p.buy ? "green" : "red"}>{p.buy ? "多" : "空"}</em> <small>{p.frame}</small>
    </strong>
  );
}
function Chart({ p, choose, live = false, large = false }) {
  const frame = { H1: 1, H4: 4, D1: 24 }[p.frame] * 3600000;
  const bars = [28, 40, 35, 22, 10, 21, 31, 34, 50, 40, 28, 19, 11, 19, 28, 33, 40, 30, 35, 42].map(
    (h, i) => {
      const step = (p.buy ? -1 : 1) * 0.00003,
        start = point(p, i),
        other = start + (h + 12) * step;
      const at = Date.UTC(2026, 11, 31, p.frame === "H1" ? 2 : 0) - (20 - i) * frame;
      return {
        start: at,
        end: at + frame,
        low: price(Math.min(start, other)),
        high: price(Math.max(start, other)),
        open: price(start + h * step),
        close: price(start + (h + (i % 3 ? 9 : -8)) * step),
      };
    },
  );
  const orders = live ? facts(p).orders : null;
  const pending = orders?.actual ? { entry: orders.actual } : null;
  const points = p.anchors.map((i) => ({ start: bars[i].start, price: price(point(p, i)) }));
  const mismatch = pending && pending.entry !== target(p);
  return (
    <div
      className="plot"
      onClick={
        choose
          ? (e) => {
              const rect = e.currentTarget.getBoundingClientRect();
              const x = ((e.clientX - rect.left) * 320) / rect.width;
              if (x <= 219) choose(Math.min(19, Math.max(0, Math.round(((x - 4) * 19) / 210))));
            }
          : undefined
      }
    >
      <Shared.PreviewPlot
        bars={bars}
        points={points}
        large={large || !!choose || !!mismatch || p.profit}
        execution={{ side: side(p), price: quote(p) }}
        broker={pending ? { price: pending.entry, sl: 0 } : undefined}
        preview={{
          entry: pending && !mismatch ? 0 : target(p),
          stop: +p.sl,
          take: p.profit ? +p.tp : 0,
          digits: 5,
        }}
      />
    </div>
  );
}
function Plan({ p, stale, onClick }) {
  const f = facts(p),
    old = stale && !ended(p),
    normal = !old && !f.warn && !ended(p);
  return (
    <button className="plan" onClick={onClick}>
      <div className="row">
        <Heading p={p} />
        <span className={"status " + (old || f.warn ? "amber" : f.wait ? "blue" : "green")}>
          {old ? "待重新核实" : f.title}
          <ChevronRight size={15} />
        </span>
      </div>
      {p.name?.trim() && <div className="plan-name">{p.name}</div>}
      <div className="row numbers">
        <span>
          {old && !f.stale ? "上次 · " : ""}
          {f.qty}
        </span>
        {normal && (f.wait ? <b className="blue">{due(p)} 复核</b> : <b>{Shared.net(p)}</b>)}
      </div>
      <PriceRows f={f} stale={old} />
      {!normal && <div className="hint">{old ? "10:03 后未更新 · 当前状态未知" : f.next}</div>}
    </button>
  );
}
function Rules({ p, f, go, old }) {
  const [show, expand] = useState("");
  const filled = f.open.length > 0,
    ok = !old && !f.unknown && !f.position?.gap && !f.orders?.gap;
  const verified = ok && !!(filled || f.pending.length);
  const active = [...f.open, ...f.pending];
  const mixed = new Set(active.map((t) => t.tp)).size > 1;
  const tp = active.length ? (mixed ? null : active[0].tp) : p.profit ? p.tp : null;
  const rows = {
    entry: [
      filled && !f.pending.length
        ? "均价 " + f.entry + " · " + volume(f.open) + " 手"
        : p.frame + " 趋势线 · " + (p.buy ? "Buy Stop" : "Sell Stop"),
      old
        ? "上次记录"
        : f.s === "refused"
          ? f.title
          : f.partial
            ? "部分成交"
            : filled
              ? "已成交"
              : f.wait
                ? "已挂单"
                : f.title,
      f.qty +
        " · " +
        (f.partial || f.s === "remainder"
          ? "余单仍可能成交，首票成交即停止滚动。"
          : "一次入场机会，成交后不再补挂。"),
    ],
    protection: [
      old
        ? "等待有效快照"
        : f.unknown
          ? "保本回执未核实"
          : f.s === "missing"
            ? "缺止损，立即核对"
            : p.legacy
              ? "各票按实际止损执行"
              : f.differing || (f.safe && f.pending.length)
                ? "按原授权逐票执行"
                : f.s === "safe"
                  ? "止损已移至各自开仓价"
                  : p.protect
                    ? (p.buy ? "Bid ≥ " : "Ask ≤ ") + p.be + " 时保本"
                    : filled
                      ? "仅保留券商止损"
                      : "初始止损随挂单提交",
      !ok
        ? "待核对"
        : f.s === "safe"
          ? "已执行"
          : verified
            ? f.position?.split || (f.position && f.orders)
              ? "逐票查看"
              : f.sl
            : "计划 " + p.sl,
      p.legacy
        ? "核对每票止损，汇总均价不作为执行价。"
        : ok
          ? f.s === "safe"
            ? "价格保本不含手续费、隔夜费及滑点。"
            : p.protect
              ? "每笔按各自实际成交价移动止损。"
              : "固定止损，不自动移动。"
          : "恢复后先对账，不重复发送指令。",
    ],
    exit: [
      mixed ? "各票止盈设置不同" : tp ? "券商 TP · 各票全部余仓" : "",
      mixed ? "逐票查看" : tp || "未设置",
      old
        ? "上次记录，等待重连核实"
        : mixed
          ? "按每票当前批准的范围核对。"
          : tp
            ? verified
              ? "券商止盈已核实。"
              : "所列为计划止盈，待券商确认。"
            : "未设自动止盈。",
    ],
  };
  return (
    <>
      <div className="spread">
        <strong>计划规则</strong>
        <small>当前 v{p.revision}</small>
      </div>
      <section className="group">
        {Shared.modules
          .filter(([key]) => key !== "add")
          .map(([key, label, Icon]) => {
            const [hint, value, note] = rows[key],
              expanded = show === key;
            return (
              <div key={key} className="rule">
                <button
                  className="row"
                  aria-expanded={expanded}
                  data-tone={
                    verified
                      ? key === "entry" && (f.wait || f.warn)
                        ? "waiting"
                        : key === "exit" && !tp
                          ? undefined
                          : "done"
                      : undefined
                  }
                  onClick={() => expand(expanded ? "" : key)}
                >
                  <Icon size={19} />
                  <span>
                    <b>{label}</b>
                    {hint && <small>{hint}</small>}
                  </span>
                  <span className="rowVal">{value}</span>
                  <ChevronRight size={16} />
                </button>
                {expanded && (
                  <div className="proof">
                    <p>{note}</p>
                    <button className="link" onClick={() => go(p.tickets.length ? "tickets" : "versions")}>
                      {p.tickets.length ? "逐票查看" : "查看版本"}
                      <ChevronRight size={15} />
                    </button>
                  </div>
                )}
              </div>
            );
          })}
      </section>
    </>
  );
}
function triggerDistance(p, actual) {
  const gap = p.buy ? actual - quote(p) : quote(p) - actual;
  if (!Number.isFinite(gap) || !(actual > 0)) return "待核实";
  return gap <= 0 ? "报价已触及 · 待核实回执" : (gap * 10000).toFixed(1) + " pip";
}
function Classic({ p, bad, stale, go, showExit }) {
  const f = facts(p),
    old = stale && !ended(p),
    warn = f.warn || old;
  const live = (f.wait || ["rolling", "staggered"].includes(f.s)) && !old,
    held = !!f.open.length,
    normal = held && !warn;
  const distance = (Math.abs(+f.sl - Number(f.entry)) * 10000).toFixed(1);
  const line = p.legacy
    ? f.next
    : f.s === "safe"
      ? "已移至各自开仓价 · 持续管理至全平"
      : !p.protect && Number.isFinite(+f.sl)
        ? (+f.sl > +f.entry ? "高于" : "低于") + "入场均价 " + distance + " pip · 不自动移动"
        : f.next;
  const head = old
    ? "正在重连"
    : f.wait
      ? "等待触价" + (p.buy ? "买入" : "卖出")
      : normal
        ? (f.position.split ? "止损均价 " : "止损 ") + f.sl
        : f.title;
  return (
    <div className="plan-sheet">
      <div className="oms-overview">
        <div className="hero">
          <div className="focus">
            <div className="spread">
              <b className="kicker">
                <i className="pulse" />
                {old ? "上次记录" : ended(p) ? "核对结果" : held ? "持仓 " + f.open.length + " 笔" : "下一步"}
              </b>
              <small className={warn ? "amber" : f.wait ? "blue" : "green"}>
                {old ? "连接中断" : f.wait ? "已挂单" : warn ? "请留意" : ended(p) ? "已核清" : f.title}
              </small>
            </div>
            <div className="focusTitle">{head}</div>
            <span className="muted">
              {old
                ? "上次核实于 10:03，当前保护未知"
                : f.wait
                  ? f.orders.actual
                    ? side(p) + (p.buy ? " ≥ " : " ≤ ") + price(f.orders.actual) + " · 长期有效（GTC）"
                    : "按各票实际挂价触发 · 长期有效（GTC）"
                  : normal
                    ? line
                    : f.proof}
            </span>
            {live && (
              <button className="graph" aria-label="放大趋势线" onClick={() => go("inspect")}>
                <Chart p={p} live />
                <span className="spread">
                  <small>
                    {p.frame} 换柱复核 · {due(p)}
                  </small>
                  <ScanLine size={16} />
                </span>
              </button>
            )}
            {warn && !ended(p) && <p>{old ? "恢复后自动核对 · 保本可能延迟" : f.next}</p>}
          </div>
          {!old && !f.unknown && (f.position || f.orders) ? (
            <button className="totals" onClick={() => go("tickets")}>
              <div className="row">
                <span>{live ? f.qty + " · 已成交 0 手" : f.qty}</span>
                <b>
                  {held && <>净浮盈亏 · USD　{Shared.net(p)}</>}
                  <ChevronRight size={15} />
                </b>
              </div>
              <PriceRows f={f} />
            </button>
          ) : (
            <div className="summary">
              {old && !f.stale ? "上次 · " : ""}
              {f.qty}
            </div>
          )}
        </div>
        {p.tickets.length > 0 && !ended(p) && (
          <button className="verify" onClick={() => go("tickets")}>
            {warn ? <TriangleAlert size={16} /> : <ShieldCheck size={16} />}
            <span>
              {old
                ? "上次快照 · 待核实"
                : f.unknown
                  ? "核对原指令"
                  : f.wait
                    ? "已确认 " + f.pending.length + " 票挂单及止损"
                    : normal
                      ? "券商止损已核实 · " + f.open.length + " / " + f.open.length + " 笔"
                      : "逐票核对"}
            </span>
            <small>{old ? "10:03" : f.unknown ? "结果未知" : "8 秒前核实"}</small>
            <ChevronRight size={15} />
          </button>
        )}
        {live && (
          <button className="spread liveprice" onClick={() => go("inspect")}>
            <span>
              {side(p)} {price(quote(p))}
            </span>
            <span>
              {!f.orders.actual
                ? "各票挂价及距离 ›"
                : f.wait
                  ? "距触发 " + triggerDistance(p, f.orders.actual)
                  : "目标 " + price(target(p)) + " · 原挂 " + f.entry}
            </span>
          </button>
        )}
        {ended(p) && (
          <>
            <p>{f.next}</p>
            <Shared.Replay p={p} show={showExit} />
          </>
        )}
        {f.s === "missed" && (
          <section className="group">
            <h3>为什么没有成交</h3>
            <Pair k="趋势线投影">{price(target(p))} · Bid</Pair>
            <Pair k="图表穿线">约 10:00</Pair>
            <Pair k="当时挂单">0 票 · 距离不足</Pair>
            <p>
              09:57 至 10:03 缺少连续券商报价。图表穿线不能证明 Bid 触发。10:04 核对历史未发现成交，不追市价。
            </p>
          </section>
        )}
        {f.s === "checking" && (
          <p>EURUSD H1 最新核实至 08:00，正在补齐 09:00 收盘数据。尚未挂单，后台自动复核，无需操作。</p>
        )}
        {f.unknown && <p>指令 #DEMO-07。请核对原票的实际止损，其他保护继续。</p>}
        {f.partial && <p>余单继续核对，不补挂、不自动撤销。后到票独立接管。</p>}
        {!ended(p) && <Rules p={p} f={f} old={old} go={go} />}
        <Shared.PlanDetailLinks version={p.revision} navigate={go} />
        <Notify bad={bad} />
      </div>
    </div>
  );
}
function Inspect({ p }) {
  const f = facts(p);
  return (
    <section>
      <Heading p={p} />
      <Chart p={p} live large />
      <Pair k={"当前 " + side(p)}>{price(quote(p))}</Pair>
      <Pair k="趋势线目标价">{price(target(p))}</Pair>
      {!f.orders.actual ? (
        <>
          <Pair k="挂单均价（仅汇总）">{f.entry}</Pair>
          {f.pending.map((t) => (
            <Pair key={t.no} k={"#" + (70400 + t.no) + " · " + t.lot + " 手"}>
              {price(t.entry)} · 距触发 {triggerDistance(p, t.entry)}
            </Pair>
          ))}
        </>
      ) : (
        <>
          <Pair k="券商实际挂单价">{f.entry}</Pair>
          <Pair k="距实际挂单触发">{triggerDistance(p, f.orders.actual)}</Pair>
        </>
      )}
      <Pair k="上次 / 下次复核">
        {p.frame === "H1" ? "10:00" : "08:00"} / {due(p)}
      </Pair>
      <Pair k="券商止损">{f.sl}</Pair>
      {p.profit && <Pair k="券商止盈">{p.tp} · 已核实</Pair>}
      <p>
        {f.proof} · {f.next}
      </p>
    </section>
  );
}
function Notify({ bad }) {
  return (
    <div className={"notice " + (bad ? "amber" : "")}>
      <Bell size={15} />
      <span>{bad ? "外部通知不可用 · 可能收不到提醒" : "执行通知已开启 · 通道正常"}</span>
    </div>
  );
}
function Health({ offline, bad, checking, attention, unconfirmed }) {
  const [show, toggle] = useState(false);
  const warn = offline || bad || checking || attention || unconfirmed;
  return (
    <section className="health">
      <button className="row" onClick={() => toggle(!show)} aria-expanded={show}>
        <b className={warn ? "amber" : "green"}>
          <Radio size={17} />{" "}
          {offline
            ? "连接中断"
            : bad
              ? "通知异常"
              : checking
                ? "行情待核验"
                : attention
                  ? "有计划待核对"
                  : unconfirmed
                    ? "等待券商回执"
                    : "OMS 值守正常"}
        </b>
        <small>
          {offline ? "上次核对 10:03" : "8 秒前核对"} <ChevronDown size={15} />
        </small>
      </button>
      {show && (
        <>
          <Pair k="账户桥接">{offline ? "正在重连" : "在线"}</Pair>
          <Pair k="执行进程">巡检完成 · 3 秒前</Pair>
          <Pair k="行情">{checking ? "EURUSD H1 待补齐" : offline ? "券商报价过期" : "更新正常"}</Pair>
          <Pair k="订单核对">
            {offline
              ? "待重连后核实"
              : attention
                ? "存在待核对项"
                : unconfirmed
                  ? "存在在途指令"
                  : "快照完整"}
          </Pair>
          <Notify bad={bad} />
          <p>UTC+8 · 示例时钟。通道正常仅表示可用，不能证明手机已收到通知。</p>
        </>
      )}
    </section>
  );
}
function Input({ label, value, set, integer = false }) {
  return (
    <label className="pair">
      <span>{label}</span>
      <input
        aria-label={label}
        inputMode={integer ? "numeric" : "decimal"}
        maxLength={12}
        value={value}
        onChange={(e) => set(e.target.value)}
      />
    </label>
  );
}
function Toggle({ label, on, toggle }) {
  return (
    <button className="pair toggle" role="switch" aria-checked={on} onClick={toggle}>
      {label}
      <i />
    </button>
  );
}
function Frames({ p, patch }) {
  return (
    <div className="seg wide">
      {["H1", "H4", "D1"].map((frame) => (
        <button
          key={frame}
          aria-pressed={p.frame === frame}
          onClick={() => {
            if (p.frame !== frame) patch({ frame, anchors: [4, 12] });
          }}
        >
          {frame}
        </button>
      ))}
    </div>
  );
}
function Editor({ p, patch, open, bad, section, expand, rename, saved }) {
  const parts = sizes(p),
    error = issue(p),
    order = p.buy ? "Buy Stop" : "Sell Stop";
  const riskSection = error.startsWith("保本") ? "protection" : error.startsWith("止盈") ? "exit" : "entry";
  const panel = (name, summary) => ({
    name,
    summary: error && riskSection === name ? "请核对 · " + summary : summary,
    open: section === name,
    onToggle: (shown) => expand(shown ? name : ""),
  });
  function instrument(buy, symbol) {
    const next = defaults(buy, symbol);
    patch({ ...next, lots: p.lots, parts: p.parts, profit: p.profit, protect: p.protect });
    expand("entry");
  }
  return (
    <div className="plan-entry-page">
      <div className="plan-editor">
        <div className="plan-editor-scope">
          <select
            id="plan-symbol"
            aria-label="品种"
            value={p.symbol}
            onChange={(e) => instrument(p.buy, e.target.value)}
          >
            <option>EURUSD</option>
            <option>USDCAD</option>
          </select>
          <ToggleGroup
            className="entry-segment entry-side"
            aria-label="持仓方向"
            value={[p.buy ? "buy" : "sell"]}
            onValueChange={(v) => {
              if (v.length && (v[0] === "buy") !== p.buy) instrument(v[0] === "buy", p.symbol);
            }}
          >
            <ToggleGroupItem value="buy">
              <ArrowUpRight size={16} />
              做多
            </ToggleGroupItem>
            <ToggleGroupItem value="sell">
              <ArrowDownRight size={16} />
              做空
            </ToggleGroupItem>
          </ToggleGroup>
        </div>
        {p.name?.trim() && (
          <button className="entry-name" onClick={() => rename(true)}>
            {p.name}
          </button>
        )}
        <div className="plan-editor-modules">
          <PlanModule
            {...panel(
              "entry",
              p.frame +
                " 趋势线 · " +
                order +
                " · " +
                price(target(p)) +
                "\n" +
                (parts.length ? p.lots + " 手 / " + parts.length + " 份" : "请核对手数与份数") +
                " · 初始止损 " +
                (p.sl || "待填"),
            )}
            badge="趋势线触价挂单"
          >
            <div className="entry-editor">
              <Frames p={p} patch={patch} />
              <button className="entry-chart link" onClick={open} aria-label="调整锚点">
                <span className="entry-chart-meta">
                  {side(p)} {price(quote(p))}
                  <strong>
                    {order} · {price(target(p))}
                  </strong>
                </span>
                <Chart p={p} />
                <span className="chart-action">
                  <Waypoints size={15} />
                  调整锚点
                  <ChevronRight size={15} />
                </span>
              </button>
              <div className="entry-prices">
                <Input label="初始止损" value={p.sl} set={(sl) => patch({ sl })} />
                <Input label="总手数" value={p.lots} set={(lots) => patch({ lots })} />
              </div>
              <Shared.OrderParts
                value={p.parts}
                change={(parts) => patch({ parts })}
                total={p.lots}
                rule={{ lot_min: "0.01", lot_step: "0.01", lot_max: "100" }}
              />
              <TradingDisclosure title="执行限制" meta="风险上限 · 点差">
                <p>
                  示例单步风险上限 30 USD，账户上限 50 USD。最大提交点差 {cad(p) ? "3.5" : "3"}{" "}
                  pip。换柱复核，不追市价。
                </p>
                <p>切换品种或方向会重置示例价格，请重新核对趋势线和止损。</p>
              </TradingDisclosure>
            </div>
          </PlanModule>
          <PlanModule
            {...panel(
              "protection",
              p.protect
                ? (p.buy ? "Bid ≥ " : "Ask ≤ ") + (p.be || "待填") + " · 逐票移至保本"
                : "仅初始止损 · 不自动移动",
            )}
            badge="可选"
          >
            <Toggle label="到价移至保本" on={p.protect} toggle={() => patch({ protect: !p.protect })} />
            {p.protect && <Input label="保本触发价" value={p.be} set={(be) => patch({ be })} />}
            <p>
              {p.protect
                ? (p.buy ? "Bid 上升" : "Ask 下降") + "至触发价后，逐票移至各自开仓价，不含费用。"
                : "每票挂单均附初始止损。可在成交后再添加保本。"}
            </p>
          </PlanModule>
          <PlanModule name="add" open={false} disabled summary="暂不开放" onToggle={() => {}} />
          <PlanModule
            {...panel("exit", p.profit ? "券商止盈 " + (p.tp || "待填") + " · 各票全部余仓" : "未设置止盈")}
            badge="可选"
          >
            <Toggle label="固定止盈" on={p.profit} toggle={() => patch({ profit: !p.profit })} />
            {p.profit && <Input label="券商止盈价" value={p.tp} set={(tp) => patch({ tp })} />}
            <p>
              {p.profit
                ? "挂单附带止盈，到价平掉本票全部余仓。"
                : "可保留止损并手动平仓，或设置固定券商止盈。"}
            </p>
          </PlanModule>
        </div>
        <p>长期有效（GTC） · 成交后持续管理至全部平仓</p>
        <Notify bad={bad} />
        {saved && (
          <p role="status" className="green">
            草稿已保存至本页，刷新后清除
          </p>
        )}
      </div>
    </div>
  );
}
function Edit({ p, patch, open, manage, bad }) {
  return (
    <>
      <p className="callout">当前 v{p.revision} 继续值守。审阅并确认后才应用调整。</p>
      <section>
        <Heading p={p} />
        {!manage ? (
          <>
            <Frames p={p} patch={patch} />
            <button className="pair link" onClick={open}>
              趋势线突破 · {p.frame}
              <span>
                调整锚点 <ChevronRight size={16} />
              </span>
            </button>
            <Chart p={p} />
            <Pair k={side(p) + " " + price(quote(p))}>
              {p.buy ? "Buy Stop" : "Sell Stop"} · {price(target(p))}
            </Pair>
          </>
        ) : (
          <Pair k="实际入场价">{price(target(p))}</Pair>
        )}
      </section>
      <section>
        <Pair k={manage ? "本次在管" : "已定总量"}>
          {p.lots} 手 · {p.parts} 票
        </Pair>
        {p.locked ? (
          <Pair k="已保本">保留现有止损</Pair>
        ) : (
          <Input label={manage ? "持仓止损" : "初始止损"} value={p.sl} set={(sl) => patch({ sl })} />
        )}
      </section>
      <section>
        {!p.locked && (
          <>
            <Toggle label="到价移至保本" on={p.protect} toggle={() => patch({ protect: !p.protect })} />
            {p.protect && (
              <>
                <Input label="保本触发价" value={p.be} set={(be) => patch({ be })} />
                <p className="sub">{p.buy ? "Bid 上升" : "Ask 下降"}至此价，逐票移至实际开仓价。</p>
              </>
            )}
          </>
        )}
        <Toggle label="固定止盈" on={p.profit} toggle={() => patch({ profit: !p.profit })} />
        {p.profit && <Input label="券商止盈价" value={p.tp} set={(tp) => patch({ tp })} />}
      </section>
      <Notify bad={bad} />
      <p>长期有效 · 持仓管理至全平。金额含示例费用，不含滑点。</p>
    </>
  );
}
function Review({ p, edit, manage, bad, previous }) {
  const f = sizes(p);
  return (
    <>
      <section>
        <Heading p={p} />
        {p.name?.trim() && <p>{p.name}</p>}
        <p>模拟账户 · {edit ? "调整至 v" + (p.revision + 1) + " · 原版仍生效" : "趋势线突破 · 长期挂单"}</p>
        {edit && (
          <details open>
            <summary>核对调整前后</summary>
            <p>
              原版 v{previous.revision} · {Shared.approval(previous, manage)}
            </p>
            <p>
              本次 v{previous.revision + 1} · {Shared.approval(p, manage)}
            </p>
            {manage && <p>仅限本次持仓，余单仍按原规则。</p>}
          </details>
        )}
        {!manage && (
          <>
            <Pair k="目标试算">
              {p.buy ? "Buy Stop" : "Sell Stop"} {price(target(p))}
            </Pair>
            <Pair k="触发报价">
              {side(p)} {price(quote(p))}
            </Pair>
            <details>
              <summary>核对趋势线及行情</summary>
              <Chart p={p} />
              <Pair k="锚点 A / B">
                前 {20 - p.anchors[0]} / {20 - p.anchors[1]} 柱
              </Pair>
              <Pair k="行情版本">示例 07 · {p.frame}</Pair>
            </details>
          </>
        )}
        <Pair k={manage ? "在管手数" : "总手数"}>
          {p.lots} 手 · {f.length} 票
        </Pair>
        <Pair k="逐票手数">{f.join(" / ")}</Pair>
        <Pair k="固定止损">{p.locked ? "保留逐票保本" : p.sl}</Pair>
        <Pair k="到价保本">
          {p.locked ? "已执行" : p.protect ? (p.buy ? "Bid ≥ " : "Ask ≤ ") + p.be : "未启用"}
        </Pair>
        <Pair k="逐票止盈">{p.profit ? p.tp + " · 全部余仓" : "未设置"}</Pair>
        <Notify bad={bad} />
      </section>
      <section>
        <h3>风险试算</h3>
        <Pair k="止损价差风险">{usd(risk(p))}</Pair>
        <Pair k="示例费用">{usd(+p.lots * 8)}</Pair>
        <Pair k="预计合计">
          <span className="blue">{usd(estimate(p))}</span>
        </Pair>
        <p>
          示例单步上限 30 USD · 账户上限 50 USD。{cad(p) ? "按示例汇率 1.44620 折算。" : ""}
          滑点可能扩大损失。保本不含手续费和隔夜费。
        </p>
      </section>
      <section>
        <h3>{manage ? "调整范围" : "启动后"}</h3>
        <p>
          {manage
            ? "只调整当前持仓，不改余单。"
            : "每根 " + p.frame + " 收盘后复核挂单。首票成交即停止滚动，余单继续核对，不自动补挂或撤销。"}
        </p>
        <p>断线期间原挂单仍可能成交，改价和保本可能延迟。持仓管理至全平。</p>
      </section>
    </>
  );
}
function Tickets({ p, stale, selected, show }) {
  const native = !stale && !selected && !["unknown", "missing"].includes(p.stage) && facts(p).open.length > 0;
  const f = facts(p);
  return (
    <>
      <section>
        <Heading p={p} />
        <p>
          {stale && !f.stale ? "上次 · " : ""}
          {f.qty} · {stale ? "待重新核实" : f.title}
        </p>
        {!selected && <PriceRows f={f} stale={stale} />}
        {!selected && !stale && !f.unknown && (f.position || f.orders) && (
          <p>按各票剩余手数加权。实际触发和执行以每票价格为准。</p>
        )}
        {f.unknown && (
          <div className="callout caution">保本指令 #DEMO-07 · 未收到回执，请核对原票。禁止重复提交。</div>
        )}
      </section>
      {native && <Shared.Holdings p={p} show={show} />}
      {p.tickets
        .filter((t) => (selected ? t.no === selected : !native || t.state !== "open"))
        .sort((a, b) => Number(b.state === "pending") - Number(a.state === "pending"))
        .map((t) => (
          <section key={t.no}>
            {!selected && t === f.pending[0] && (
              <h3>
                活动挂单 · {f.pending.length} 票 · {volume(f.pending)} 手
              </h3>
            )}
            <div className="row">
              <b>
                示例票{" "}
                {t.state === "unsent" || t.state === "refused" ? "第 " + t.no + " 份" : "#" + (70400 + t.no)}{" "}
                · {t.lot} 手
              </b>
              <span className="blue">
                {stale ? "上次 · " : ""}
                {
                  {
                    open: "持仓",
                    pending: "仍挂",
                    closed: "已平仓",
                    cancelled: "已撤",
                    unsent: "未派发",
                    refused: "券商拒绝",
                  }[t.state]
                }
              </span>
            </div>
            {["open", "pending"].includes(t.state) && (
              <>
                <Pair k="适用版本">v{t.revision}</Pair>
                <Pair k={t.state === "open" ? "开仓价" : "挂单价"}>{price(t.entry)}</Pair>
                <Pair k="当前止损">
                  {stale || f.unknown ? (
                    "待核实"
                  ) : !t.sl ? (
                    <span className="amber">无止损</span>
                  ) : (
                    t.sl + (t.safe ? " · 已保本" : "")
                  )}
                </Pair>
                <Pair k="券商止盈">{stale ? "待核实" : t.tp ? t.tp + " · 已核实" : "未设置"}</Pair>
                {!t.safe && t.state === "open" && t.protect && !f.unknown && !stale && (
                  <p>本票独立等待保本条件 · {t.be}</p>
                )}
              </>
            )}
            {t.state === "closed" && (
              <>
                <Pair k="入场价">{price(t.entry)}</Pair>
                <Pair k="平仓价">{t.receipt?.price ?? "待核对"}</Pair>
                <Pair k="已实现净盈亏">{t.receipt ? usd(Number(t.receipt.net)) : "净额待核对"}</Pair>
              </>
            )}
            {t.state === "refused" && <p>券商拒绝 · 挂单距离不足</p>}
          </section>
        ))}
    </>
  );
}
const labels = {
  confirm: "挂单确认",
  restore: "行情恢复",
  roll: "改价确认",
  fill: "成交",
  later: "余单成交",
  reduce: "部分平仓",
  protect: "保本",
  recover: "重连成功",
  check: "核实成功",
  close: "平仓",
  stop: "止损",
  refuse: "拒单",
};
const actionText = { withdraw: "撤销入场", cancel: "撤销剩余挂单", manual: "手动平仓" };
function advance(p, key, bad) {
  const f = facts(p);
  const withRows = (fn, s, msg) => record({ ...p, tickets: p.tickets.map(fn) }, s, msg);
  switch (key) {
    case "restore":
      return record(p, "sending", "行情已补齐，目标复核通过，提交挂单");
    case "confirm":
      return record(
        { ...p, tickets: rowsFor(p, "pending") },
        "waiting",
        "券商确认 " + sizes(p).length + " 票 GTC 挂单及止损" + (bad ? "，外部通知不可用" : "，通知已提交"),
      );
    case "reduce":
      return withRows(
        (t) => (t.no === 3 ? { ...t, lot: "0.02" } : t),
        "weighted",
        "第三票已平 0.02 手，按余仓重新汇总",
      );
    case "roll":
      return withRows(
        (t) => ({ ...t, entry: target(p) }),
        "waiting",
        "改价已确认，逐票核对挂单 " + price(target(p)),
      );
    case "fill":
      return withRows((t) => ({ ...t, state: "open" }), "held", "全部成交，逐票接管并核实初始止损");
    case "later": {
      const next = withRows(
        (t) =>
          t.state === "pending"
            ? { ...t, state: "open", entry: +price(t.entry + (f.safe ? (p.buy ? 1 : -1) * 0.00002 : 0)) }
            : t,
        "held",
        "余单成交 " + volume(f.pending) + " 手，按票独立接管",
      );
      const ticket = f.pending[0];
      if (
        f.safe ||
        facts(next).differing ||
        new Set(next.tickets.filter((t) => t.state === "open").map((t) => t.sl)).size > 1
      )
        next.stage = "late";
      return {
        ...next,
        protect: ticket.protect,
        be: ticket.be,
        sl: ticket.sl,
        profit: !!ticket.tp,
        tp: ticket.tp ?? next.tp,
      };
    }
    case "recover":
      return record(
        record(p, "offline", "桥接已恢复，正在比对订单及历史"),
        "held",
        "已恢复值守 · 核实全部持仓和止损，解除提醒",
      );
    case "check":
      return protect(record(p, "unknown", "核对原指令及最新券商快照，未重复发送"));
    case "protect":
      return protect(p);
    case "manual":
      return close(p, "手动平仓");
    case "stop":
      return close(p, "券商止损");
    case "close":
      return close(p, f.open.every((t) => t.tp) ? "券商止盈" : "手动平仓");
    case "withdraw":
    case "cancel":
      return withRows(
        (t) => (t.state === "pending" ? { ...t, state: "cancelled" } : t),
        f.open.length ? (f.safe ? "safe" : "held") : "cancelled",
        "撤销已核实，无在途指令" + (f.open.length ? "，继续管理持仓" : ""),
      );
  }
}
function demos(p) {
  const movable = facts(p).open.some((t) => t.protect && !t.safe);
  return (
    {
      checking: ["restore"],
      sending: ["confirm"],
      rolling: ["roll"],
      staggered: ["roll"],
      weighted: p.tickets[2]?.lot === "0.04" ? ["reduce"] : [],
      waiting: ["fill"],
      partial: [...(movable ? ["protect"] : []), "later", "stop"],
      remainder: ["later"],
      held: [p.protect ? "protect" : "close"],
      late: movable ? ["protect"] : ["close"],
      safe: ["close"],
      offline: ["recover"],
      unknown: ["check"],
    }[p.stage] ?? []
  );
}
// A native modal keeps focus and Escape local to this offline device.
function Sheet({ title, close, children }) {
  const ref = useRef(null);
  useLayoutEffect(() => {
    const el = ref.current;
    const fit = () => {
      const box = el.parentElement.getBoundingClientRect();
      el.style.left = box.left + "px";
      const bottom =
        el.closest(".device").querySelector(".simulator")?.getBoundingClientRect().bottom ?? box.bottom;
      el.style.bottom = window.innerHeight - bottom + "px";
      el.style.width = box.width + "px";
      el.style.maxHeight = box.height * 0.95 + "px";
    };
    fit();
    el.showModal();
    el.querySelector("input")?.focus();
    window.addEventListener("resize", fit);
    return () => {
      window.removeEventListener("resize", fit);
      el.close();
    };
  }, []);
  return (
    <dialog
      ref={ref}
      className="action-sheet"
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
      onClick={(e) => {
        if (e.target === ref.current) {
          const rect = e.currentTarget.getBoundingClientRect();
          if (
            e.clientY < rect.top ||
            e.clientY > rect.bottom ||
            e.clientX < rect.left ||
            e.clientX > rect.right
          )
            close();
        }
      }}
    >
      <div className="row">
        <strong>{title}</strong>
        <button aria-label="关闭" onClick={close}>
          <X size={20} />
        </button>
      </div>
      {children}
    </dialog>
  );
}
const exampleAccount = {
  identity: { environment: "demo", broker: "模拟账户", login: "预览账户", currency: "USD" },
};
function App() {
  const [sheet, showSheet] = useState("");
  const [orderOrigin, returnTo] = useState("tickets");
  function showOrder(id, origin) {
    selectTicket(id);
    returnTo(origin);
    go("order");
  }

  const [section, expand] = useState(
      params.get("scene") === "edit" && params.get("module") === "entry" ? "entry" : "",
    ),
    [naming, rename] = useState(false),
    [saved, save] = useState(null);

  const [origin, from] = useState("timeline"),
    [event, selectEvent] = useState(""),
    [ticket, selectTicket] = useState(null),
    [filterBy, filterTo] = useState("全部");
  const initial = scenes.find(([s]) => s === params.get("scene"))?.[0] ?? "list";
  const isCase = (s) => !["list", "edit", "review", "notice"].includes(s);
  const [light, theme] = useState(params.has("light")),
    [big, font] = useState(params.has("big"));
  const [screen, go] = useState(initial),
    [bad, setBad] = useState(initial === "notice"),
    [draft, set] = useState(model),
    [edit, editing] = useState(false);
  const [rows, setRows] = useState(() => (isCase(initial) ? scenePlans(initial) : samples));
  const [index, pick] = useState(0),
    [line, temp] = useState(model),
    [anchor, which] = useState(0),
    [action, ask] = useState("");
  const pane = useRef(null),
    pos = useRef(0),
    positions = useRef(new Map());
  const active = rows[index],
    f = facts(active),
    offline = rows.some((r) => r.stage === "offline");
  const list = screen === "list" || screen === "notice";
  const detail = Object.prototype.hasOwnProperty.call(titleOf, screen);
  const manage = edit && f.open.length > 0;
  const current =
    screen === "chart"
      ? "edit"
      : scenes.some(([s]) => s === screen)
        ? screen
        : ({ sending: "review", late: "held", remainder: "partial", cancelled: "closed" }[active.stage] ??
          active.stage);
  const groups = [
    ["需要处理", processing],
    ["正在值守", (p) => !processing(p) && !ended(p)],
    ["已结束", ended],
  ];
  const [dirty, markDirty] = useState(false);
  const patch = (values) => {
    markDirty(true);
    set({ ...draft, ...values });
  };
  function create(resume = false) {
    showSheet("");
    markDirty(false);
    editing(false);
    expand("");
    rename(false);
    set(resume ? saved : model);
    positions.current.clear();
    pos.current = pane.current.scrollTop;
    go("edit");
  }
  function navigate(s) {
    markDirty(false);
    expand("");
    rename(false);
    filterTo("全部");
    if (s === "list") {
      go("list");
      return;
    }
    editing(false);
    setBad(s === "notice");
    positions.current.clear();
    pos.current = 0;
    set(model);
    pick(0);
    setRows(isCase(s) ? scenePlans(s) : samples);
    go(s);
  }
  function update(p) {
    positions.current.clear();
    setRows(rows.map((row, i) => (index === i ? p : row)));
    go(p.stage);
  }
  function begin() {
    markDirty(false);
    showSheet("");
    const held = f.open.length > 0,
      t = f.open[0];
    editing(true);
    positions.current.delete("edit");
    set({
      ...active,
      lots: held ? volume(f.open) : active.lots,
      parts: String(held ? f.open.length : sizes(active).length),
      locked: !!t?.safe,
      entry: held ? t.entry : undefined,
      sl: t?.sl ?? active.sl,
    });
    positions.current.delete("review");
    go("edit");
  }
  function apply() {
    if (!edit) {
      filterTo("全部");
      positions.current.clear();
      if (draft.localDraft) save(null);
      const p = fixture("sending", draft);
      setRows([p, ...rows]);
      pick(0);
      pos.current = 0;
      go(p.stage);
      return;
    }
    const tickets = active.tickets.map((t) =>
      t.state === (manage ? "open" : "pending")
        ? {
            ...t,
            entry: manage ? t.entry : target(draft),
            sl: draft.locked ? t.sl : draft.sl,
            initialSL: manage ? t.initialSL : draft.sl,
            revision: active.revision + 1,
            tp: draft.profit ? draft.tp : null,
            protect: draft.protect,
            be: draft.be,
          }
        : t,
    );
    const revision = active.revision + 1;
    const p = {
      ...active,
      ...draft,
      revision,
      tickets,
      lots: active.lots,
      parts: active.parts,
      entry: manage ? active.entry : undefined,
      locked: undefined,
    };
    const changed = record(p, p.stage, "调整已批准，开始核对券商订单");
    update(
      record(
        changed,
        p.stage,
        "v" + revision + " 生效 · " + (tickets.length ? "逐票核对完成" : "尚未挂单"),
        null,
        Shared.approval(draft, manage),
      ),
    );
    editing(false);
  }
  useLayoutEffect(() => {
    if (list) pane.current.scrollTop = pos.current;
  }, [screen, active]);
  const error =
    issue(draft) ||
    (manage && !draft.locked && (draft.buy ? +draft.sl < +f.open[0].sl : +draft.sl > +f.open[0].sl)
      ? "预览仅演示收紧持仓止损。"
      : "");
  const back = () =>
    go(
      {
        review: "edit",
        chart: "edit",
        tickets: active.stage,
        order: orderOrigin,
        event: origin,
        versions: active.stage,
        timeline: active.stage,
        inspect: active.stage,

        confirm: active.stage,
        edit: edit ? active.stage : "list",
      }[screen] ?? "list",
    );
  const title = list
    ? "交易计划"
    : ({
        edit: edit ? (manage ? "调整保护" : "调整计划") : "新建计划",
        chart: "趋势线锚点",
        review: edit ? "审阅调整" : "审阅计划",
        tickets: "逐票核对",
        order: "订单详情",
        event: "记录详情",
        versions: "交易思路与版本",
        timeline: "过程记录",
        inspect: "查看趋势线",

        confirm: "确认操作",
      }[screen] ?? "计划详情");
  const controls = offline
    ? []
    : f.pending.length || !f.open.length
      ? [f.partial || f.s === "remainder" ? "cancel" : "withdraw", ...(f.open.length ? ["manual"] : [])]
      : ["manual"];
  const canEdit =
    !offline &&
    new Set(f.open.map((t) => t.entry)).size <= 1 &&
    ["waiting", "held", "safe", "checking", "partial", "missed"].includes(f.s);
  const hasManage =
    detail && !offline && !ended(active) && !["sending", "rolling", "staggered", "unknown"].includes(f.s);
  const filters = {
    全部: () => true,
    持仓: (p) => facts(p).open.length > 0,
    挂单: (p) => facts(p).pending.length > 0,
  };
  const build = ["edit", "review", "chart"].includes(screen);

  const openChart = () => {
    temp(draft);
    which(0);
    go("chart");
  };
  const tools = (
    <div className="tools">
      <button aria-label="切换主题" onClick={() => theme(!light)}>
        {light ? <Moon /> : <Sun />}
      </button>
      <button aria-label="大字号" aria-pressed={big} onClick={() => font(!big)}>
        <Type />
      </button>
      <button
        aria-label="重置预览"
        onClick={() => {
          pos.current = 0;
          if (list) pane.current.scrollTop = 0;
          filterTo("全部");
          setRows(samples);
          save(null);
          markDirty(false);
          expand("");
          rename(false);
          setBad(false);
          pick(0);
          editing(false);
          go("list");
          set(model);
        }}
      >
        <RotateCcw />
      </button>
    </div>
  );
  return (
    <main className={light ? "light" : ""}>
      <aside>
        <div className="brand">
          <Activity />
          Market Watch
        </div>
        <h1>个人盯盘助手</h1>
        <small>{version}</small>
        <nav>
          {scenes.map(([s, label, I]) => (
            <button key={s} aria-pressed={current === s} onClick={() => navigate(s)}>
              <I size={17} />
              {label}
              {current === s && <ChevronRight size={16} />}
            </button>
          ))}
        </nav>
        {tools}
        <p>
          交互预览 · 全部为虚构数据
          <br />
          仅在本页演示，不连接交易账户。
        </p>
      </aside>
      <div className="device">
        <div className="bar">
          <label>
            预览 · v2.14.0 R6 <ChevronDown size={15} />
            <select aria-label="预览场景" value={current} onChange={(e) => navigate(e.target.value)}>
              {scenes.map(([s, label]) => (
                <option key={s} value={s}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          {tools}
        </div>
        <Shared.CandleProvider light={light} report={() => {}}>
          <article
            className={"mobile-app mobile-trading" + (big ? " big" : "")}
            data-theme={light ? "light" : "dark"}
            data-screen={screen}
          >
            {list ? (
              <>
                <header>
                  <button
                    className="trading-account-trigger"
                    aria-label="查看模拟账户"
                    onClick={() => showSheet("account")}
                  >
                    <Shared.AccountIdentity
                      account={exampleAccount}
                      picker
                      permission
                      connection={{
                        state: offline ? "disconnected" : "connected",
                        label: offline ? "MT4 已断开" : "MT4 已连接",
                      }}
                    />
                  </button>
                  <button aria-label="计划状态说明" onClick={() => showSheet("help")}>
                    <CircleHelp size={20} />
                  </button>
                  <button aria-label="新建计划" disabled={offline} onClick={() => showSheet("create")}>
                    <Plus size={22} />
                  </button>
                </header>
                <div className="trade-tabs" aria-label="交易视图">
                  {["概览", "计划", "订单", "历史"].map((name) => (
                    <button
                      key={name}
                      aria-current={name === "计划" ? "page" : undefined}
                      onClick={() => (name === "计划" ? (pane.current.scrollTop = 0) : showSheet(name))}
                    >
                      {name}
                    </button>
                  ))}
                </div>
                <div ref={pane} className="scroll">
                  <Health
                    key={screen}
                    offline={offline}
                    bad={bad}
                    checking={rows.some((p) => p.stage === "checking")}
                    attention={rows.some(processing)}
                    unconfirmed={rows.some((p) => ["sending", "rolling", "staggered"].includes(p.stage))}
                  />
                  {bad && (
                    <div className="callout caution">
                      <Bell size={16} />
                      外部通知不可用。站内仍记录事件，手机可能收不到告警。
                    </div>
                  )}
                  {saved && (
                    <button className="pair draft-link" disabled={offline} onClick={() => create(true)}>
                      <span>继续编辑草稿</span>
                      <b>{saved.name?.trim() || saved.symbol + " · " + saved.frame}</b>
                      <ChevronRight size={16} />
                    </button>
                  )}
                  {groups.map(([name, filter]) => {
                    const all = rows.filter(filter);
                    const watch = name === "正在值守";
                    const items = watch ? all.filter(filters[filterBy]) : all;
                    return all.length ? (
                      <div key={name}>
                        <div className="group">
                          <b>
                            {name} <small>{all.length}</small>
                          </b>
                          {watch && <small>{offline ? "上次快照" : "净浮盈亏 · USD"}</small>}
                        </div>
                        {watch && (
                          <div className="filters">
                            {Object.entries(filters).map(([label, test]) => (
                              <button
                                key={label}
                                aria-pressed={label === filterBy}
                                onClick={() => filterTo(label)}
                              >
                                {label} {all.filter(test).length}
                              </button>
                            ))}
                          </div>
                        )}
                        {!items.length && <p>暂无{filterBy}计划</p>}
                        <section className="rows">
                          {items.map((p, i) => (
                            <Plan
                              key={i}
                              p={p}
                              stale={offline}
                              onClick={() => {
                                pos.current = pane.current.scrollTop;
                                positions.current.clear();
                                pick(rows.indexOf(p));
                                go(p.stage);
                              }}
                            />
                          ))}
                        </section>
                      </div>
                    ) : null;
                  })}
                  <p className="footnote">模拟演示 · 数据仅在本页有效</p>
                </div>
              </>
            ) : (
              <Shared.Page
                title={detail ? <Heading p={active} /> : title}
                positions={positions.current}
                screen={screen}
                back={() => (screen === "edit" && dirty ? showSheet("discard") : back())}
                subtitle={
                  <>
                    MT4 模拟 · USD
                    {screen === "edit" && !edit && (
                      <button
                        className="edit-name"
                        aria-label="编辑计划名称"
                        onClick={() => {
                          rename(true);
                        }}
                      >
                        <Pencil size={18} />
                      </button>
                    )}
                    {(!build || edit) &&
                      " · " +
                        (f.open.length ? "持仓管理" : ended(active) ? "已结束" : "趋势线挂单") +
                        " · v" +
                        active.revision}
                  </>
                }
                manage={hasManage ? () => showSheet("more") : undefined}
              >
                <div className="plan-body">
                  {screen === "edit" &&
                    (edit ? (
                      <Edit p={draft} manage={manage} bad={bad} patch={patch} open={openChart} />
                    ) : (
                      <Editor
                        p={draft}
                        patch={patch}
                        bad={bad}
                        open={openChart}
                        section={section}
                        expand={expand}
                        rename={rename}
                        saved={saved === draft}
                      />
                    ))}
                  {screen === "chart" && (
                    <section>
                      <Heading p={line} />
                      <div className="seg wide">
                        {["H1", "H4", "D1"].map((frame) => (
                          <button
                            key={frame}
                            aria-pressed={line.frame === frame}
                            onClick={() => temp({ ...line, frame, anchors: [4, 12] })}
                          >
                            {frame}
                          </button>
                        ))}
                      </div>
                      <p>选择锚点，再点击示意图中的已收盘柱。示意图两点至少相隔三柱。</p>
                      <Chart
                        p={line}
                        choose={(v) => {
                          if (anchor === 0 ? v <= line.anchors[1] - 3 : v >= line.anchors[0] + 3) {
                            const anchors = line.anchors.slice();
                            anchors[anchor] = v;
                            temp({ ...line, anchors });
                            which(1 - anchor);
                          }
                        }}
                      />
                      {line.anchors.map((v, i) => (
                        <div className="pair" key={i}>
                          <button className={anchor === i ? "blue" : ""} onClick={() => which(i)}>
                            锚点 {i ? "B" : "A"} {anchor === i && <ScanLine size={17} />}
                          </button>
                          <select
                            aria-label={"锚点" + i}
                            value={v}
                            onChange={(e) => {
                              const anchors = line.anchors.slice();
                              anchors[i] = Number(e.target.value);
                              temp({ ...line, anchors });
                            }}
                          >
                            {Array.from({ length: 20 }, (_, j) => j)
                              .filter((j) => (i ? j >= line.anchors[0] + 3 : j <= line.anchors[1] - 3))
                              .map((j) => (
                                <option value={j} key={j}>
                                  前 {20 - j} 柱
                                </option>
                              ))}
                          </select>
                        </div>
                      ))}
                      <Pair k="预计挂单价">{price(target(line))}</Pair>
                      <p>换柱重算，实际价格以券商确认为准。</p>
                    </section>
                  )}
                  {screen === "review" && (
                    <Review previous={active} p={draft} edit={edit} manage={manage} bad={bad} />
                  )}
                  {detail && (
                    <Classic
                      p={active}
                      go={go}
                      bad={bad}
                      stale={offline}
                      showExit={(id) => showOrder(id, active.stage)}
                    />
                  )}
                  {screen === "inspect" && <Inspect p={active} />}
                  {["timeline", "versions", "event"].includes(screen) && (
                    <Shared.HistoryPage
                      p={active}
                      view={screen}
                      id={event}
                      open={(id) => {
                        selectEvent(id);
                        from(screen);
                        go("event");
                      }}
                    />
                  )}
                  {["tickets", "order"].includes(screen) && (
                    <Tickets
                      p={active}
                      stale={offline}
                      selected={screen === "order" ? ticket : null}
                      show={(id) => showOrder(id, "tickets")}
                    />
                  )}
                  {screen === "confirm" && (
                    <section>
                      <Heading p={active} />
                      <h2>{actionText[action]}</h2>
                      <Pair k="影响范围">
                        {action === "manual"
                          ? volume(f.open) + " 手持仓"
                          : f.pending.length
                            ? volume(f.pending) + " 手挂单"
                            : "尚未挂单的入场机会"}
                      </Pair>
                      <p>
                        {action === "manual"
                          ? "只平当前持仓。尚有余单时，它们仍可能成交，后台继续值守。"
                          : "撤销确认前仍可能成交。已有持仓的保护继续生效。"}
                        本次只模拟操作，不连接交易账户。
                      </p>
                    </section>
                  )}
                </div>
              </Shared.Page>
            )}
            {sheet === "discard" && (
              <Sheet title="放弃未保存的修改？" close={() => showSheet("")}>
                <button className="primary" onClick={() => showSheet("")}>
                  继续编辑
                </button>
                <button
                  className="red"
                  onClick={() => {
                    markDirty(false);
                    showSheet("");
                    back();
                  }}
                >
                  放弃修改
                </button>
              </Sheet>
            )}
            {sheet === "create" && (
              <Sheet title="新建交易计划" close={() => showSheet("")}>
                <Shared.EntryGroup>
                  <Shared.EntryRow
                    icon={Plus}
                    title="新建计划"
                    hint="趋势线触价挂单，可设置保本和止盈"
                    onClick={() => create()}
                  />
                  <Shared.EntryRow
                    icon={Layers}
                    title="已有持仓"
                    hint="选择未托管持仓，交给新计划或已有计划"
                    onClick={() => showSheet("handoff")}
                  />
                </Shared.EntryGroup>
              </Sheet>
            )}
            {sheet === "handoff" && (
              <Sheet title="已有持仓" close={() => showSheet("")}>
                <p>示例账户的持仓均已托管，没有可接管的持仓。</p>
                <button className="blue" onClick={() => showSheet("create")}>
                  返回新建菜单
                </button>
              </Sheet>
            )}
            {sheet === "account" && (
              <Sheet title="模拟账户" close={() => showSheet("")}>
                <Pair k="账户连接">{offline ? "MT4 已断开" : "MT4 已连接"}</Pair>
                <p>预览只提供一个虚构的 USD 账户。连接、许可和订单均为示例，未接入交易账户。</p>
              </Sheet>
            )}
            {sheet === "help" && (
              <Sheet title="计划状态说明" close={() => showSheet("")}>
                <p>需要处理 · 存在缺失止损、回执未知等需要本人核对的情况。</p>
                <p>正在值守 · 后台继续管理，等待行情或重连时也会显示原因。</p>
                <p>已结束 · 订单已核清，无余仓、余单或未决指令。</p>
              </Sheet>
            )}
            {["概览", "订单", "历史"].includes(sheet) && (
              <Sheet title={sheet} close={() => showSheet("")}>
                <p>本次只预览交易页的「计划」分栏。「{sheet}」沿用当前页面。</p>
              </Sheet>
            )}
            {naming && (
              <Sheet title="计划名称" close={() => rename(false)}>
                <input
                  aria-label="计划名称"
                  maxLength={120}
                  placeholder="选填，留空自动命名"
                  value={draft.name ?? ""}
                  onChange={(e) => patch({ name: e.target.value })}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" && !e.nativeEvent.isComposing) rename(false);
                  }}
                />
                <button className="primary" onClick={() => rename(false)}>
                  完成
                </button>
              </Sheet>
            )}
            {sheet === "more" && (
              <Sheet title="计划管理" close={() => showSheet("")}>
                <p>
                  {active.symbol} · v{active.revision} · {f.qty}
                </p>
                <Shared.EntryGroup>
                  {active.tickets.length > 0 && (
                    <Shared.EntryRow
                      icon={UserRoundCheck}
                      title={f.open.length ? "管理持仓" : "逐票核对"}
                      onClick={() => {
                        showSheet("");
                        go("tickets");
                      }}
                    />
                  )}
                  {canEdit && (
                    <Shared.EntryRow
                      icon={SquarePen}
                      title={f.open.length ? "调整保护" : "调整计划"}
                      hint={f.partial ? "只调整当前持仓，余单按原规则执行" : undefined}
                      onClick={begin}
                    />
                  )}
                </Shared.EntryGroup>
                <div className="risk-actions">
                  <Shared.EntryGroup>
                    {controls.map((key) => (
                      <Shared.EntryRow
                        key={key}
                        icon={CircleMinus}
                        title={actionText[key]}
                        hint={key === "manual" ? "只平当前持仓" : "撤销确认前仍可能成交"}
                        onClick={() => {
                          showSheet("");
                          ask(key);
                          go("confirm");
                        }}
                      />
                    ))}
                  </Shared.EntryGroup>
                </div>
              </Sheet>
            )}
            {screen === "edit" && (
              <footer>
                {error ? (
                  <p role="alert" className="amber">
                    {error}
                  </p>
                ) : (
                  <div className="estimate">
                    <span>预计风险 · 含费</span>
                    <b>{usd(estimate(draft))}</b>
                  </div>
                )}
                <div className={edit ? "" : "actions"}>
                  {!edit && (
                    <button
                      disabled={saved === draft}
                      onClick={() => {
                        const item = { ...draft, localDraft: true };
                        set(item);
                        save(item);
                        markDirty(false);
                      }}
                    >
                      {saved === draft ? "已保存" : "保存草稿"}
                    </button>
                  )}
                  <button
                    className="primary"
                    disabled={!!error}
                    onClick={() => {
                      go("review");
                    }}
                  >
                    {edit ? "审阅调整" : "审阅计划"}
                    {edit && <ArrowRight size={18} />}
                  </button>
                </div>
              </footer>
            )}
            {screen === "chart" && (
              <footer>
                <button
                  className="primary"
                  onClick={() => {
                    if (line !== draft) markDirty(true);
                    set(line);
                    back();
                  }}
                >
                  使用这条趋势线
                </button>
              </footer>
            )}
            {screen === "review" && (
              <footer>
                <button className="primary" onClick={apply}>
                  {edit ? "模拟确认调整" : "模拟批准并启动"}
                </button>
              </footer>
            )}
            {screen === "confirm" && (
              <footer className="demo">
                <button
                  onClick={() => {
                    back();
                    showSheet("more");
                  }}
                >
                  返回
                </button>
                <button className="red" onClick={() => update(advance(active, action))}>
                  模拟确认{actionText[action]}
                </button>
              </footer>
            )}
            {detail && (
              <footer>
                <div className="actions">
                  {active.tickets.length > 0 && (
                    <button onClick={() => go("tickets")}>
                      {offline
                        ? "上次快照"
                        : f.unknown
                          ? "核对原指令"
                          : f.partial || f.s === "refused"
                            ? "逐票核对"
                            : f.open.length
                              ? "查看持仓 · " + f.open.length
                              : f.pending.length
                                ? "查看挂单 · " + f.pending.length
                                : "查看订单"}
                    </button>
                  )}
                  {!offline && (f.wait || ["rolling", "staggered"].includes(f.s)) ? (
                    <button onClick={() => go("inspect")}>查看趋势线</button>
                  ) : canEdit ? (
                    <button onClick={begin}>调整计划</button>
                  ) : (
                    <button onClick={() => go("list")}>回到列表</button>
                  )}
                </div>
              </footer>
            )}
          </article>
        </Shared.CandleProvider>
        {detail && (!offline || f.stale) && demos(active).length > 0 && (
          <div className="demo simulator">
            {demos(active).map((key) => (
              <button key={key} className="blue" onClick={() => update(advance(active, key, bad))}>
                <Play size={13} />
                演示{labels[key]}
              </button>
            ))}
          </div>
        )}
      </div>
    </main>
  );
}
createRoot(document.getElementById("root")).render(Shared.mount(App));
