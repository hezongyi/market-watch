import { useState, useLayoutEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  ArrowLeft,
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

const version = "MW-v2.14.0-OMS-WATCH · R1";
const scenes = [
  ["list", "计划总览", Layers],
  ["edit", "新建计划", Plus],
  ["review", "审阅并启动", ClipboardCheck],
  ["checking", "等待行情核验", Clock3],
  ["waiting", "等待突破", ChartNoAxesCombined],
  ["partial", "部分成交", Waypoints],
  ["held", "持仓保护", ShieldCheck],
  ["safe", "已移至保本", Check],
  ["offline", "短时断线", WifiOff],
  ["unknown", "回执待核对", TriangleAlert],
  ["closed", "全部平仓", History],
];
const params = new URLSearchParams(location.search);
const usd = (n) => n.toFixed(2) + " USD",
  price = (n) => n.toFixed(5);
const defaults = (buy = false) => ({
  buy,
  symbol: "EURUSD",
  frame: "H1",
  lots: "0.06",
  parts: "3",
  sl: buy ? "1.06000" : "1.06500",
  be: buy ? "1.06600" : "1.05900",
  tp: buy ? "1.07500" : "1.05000",
  protect: true,
  profit: false,
  anchors: [4, 12],
});
const model = defaults();
const samples = [
  {
    ...defaults(true),
    symbol: "USDCAD",
    entry: 1.4462,
    lots: "0.05",
    sl: "1.44340",
    protect: false,
    stage: "waiting",
  },
  { ...model, entry: 1.0619, sl: "1.06420", stage: "held" },
  { ...model, entry: 1.0582, lots: "0.05", sl: "1.06010", protect: false, stage: "held" },
  { ...model, entry: 1.0577, lots: "0.03", sl: "1.06050", protect: false, stage: "held" },
  { ...model, entry: 1.0698, lots: "0.08", parts: "1", be: "1.06400", sl: "1.07200", stage: "safe" },
];
const sizes = (p) => splitLots(p.lots, p.parts, { lot_min: "0.01", lot_step: "0.01", lot_max: "100" });
const offset = (i) => ([4, 12].includes(i) ? 0 : [4, -2, 2, -3][i % 4]);
const projection = (p) => {
  const [a, b] = p.anchors;
  const sign = p.buy ? -1 : 1;
  const tick = (i) => 106210 + i * 2 + offset(i);
  return (106250 + sign * (Math.round(tick(a) + ((20 - a) * (tick(b) - tick(a))) / (b - a)) - 106250)) / 1e5;
};
const target = (p) => p.entry ?? projection(p);
const risk = (p) => Math.abs(target(p) - Number(p.sl)) * Number(p.lots) * 100000;
function issue(p) {
  const ok = (s) => /^\d+(\.\d{1,5})?$/.test(s) && Number(s) > 0;
  const beyond = (a, b) => (p.buy ? +a > +b : +a < +b);
  if (!/^\d+(\.\d{1,2})?$/.test(p.lots) || !sizes(p).length) return "手数按 0.01 递增，份数须为 1 至 10。";
  if (!ok(p.sl) || !beyond(target(p), p.sl)) return "初始止损必须" + (p.buy ? "低于" : "高于") + "预计挂单价。";
  if (p.protect && (!ok(p.be) || !beyond(p.be, target(p)))) return "保本触发价须在盈利方向。";
  if (p.profit && (!ok(p.tp) || !beyond(p.tp, p.protect ? p.be : target(p))))
    return "止盈价应在盈利方向，并晚于保本触发。";
  if (risk(p) + Number(p.lots) * 8 > 30) return "含示例费用的风险超过单步上限 30 USD，请调整手数或止损。";
  return "";
}
function facts(p) {
  const s = p.stage,
    parts = sizes(p),
    n = parts.length,
    e = price(target(p)),
    sl = s === "safe" ? e : p.sl;
  const waiting = s === "waiting",
    partial = s === "partial",
    unknown = s === "unknown",
    offline = s === "offline",
    closed = s === "closed";
  const qty =
    s === "checking"
      ? "尚未挂单 · 目标 " + p.lots + " 手"
      : waiting
        ? "已挂 " + p.lots + " 手 · " + n + " 票"
        : partial
          ? "已成 " + parts[0] + " 手 · 仍挂 " + (+p.lots - Number(parts[0])).toFixed(2) + " 手"
          : closed
            ? "余仓 0 手 · 余单 0 票"
            : (offline ? "上次持仓 " : "持仓 ") + p.lots + " 手 · " + n + " 笔";
  const title = {
    checking: "等待行情核验",
    waiting: "等待突破",
    held: p.protect ? "等待保本" : "固定止损",
    safe: "已移至保本",
    partial: "部分成交",
    offline: "正在重连",
    unknown: "止损待核对",
    closed: "已结束",
  }[s];
  const proof = {
    waiting: "券商已确认 " + n + " 票挂单及止损",
    held: n + " 笔持仓均已核实止损",
    safe: n + " 笔止损已移至各自开仓价",
    partial: "首票有止损，余单仍可能成交",
    offline: "上次核实于 10:03，当前保护未知",
    unknown: "保本修改回执缺失，当前止损未知",
    closed: "已核对平仓历史，无未决指令",
  }[s];
  const next = {
    checking: "H1 收盘柱待核验，系统自动复查",
    waiting: p.frame + " 换柱后复核挂单价",
    held: p.protect ? (p.buy ? "Bid ≥ " : "Ask ≤ ") + p.be + " 时移至保本" : "止损固定，不自动移动",
    safe: p.profit ? "等待券商止盈或止损" : "持续管理至全部平仓",
    partial: "已提醒核对余单，不补挂、不滚动",
    offline: "自动重连并核对，保本可能延迟",
    unknown: "请核对原指令，系统不会重复发送",
    closed: "本次机会已用完，不再入场",
  }[s];
  return { s, parts, n, e, sl, waiting, partial, unknown, offline, closed, qty, title, proof, next };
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
function Plan({ p, onClick }) {
  const f = facts(p),
    warn = f.unknown || f.offline || f.partial || f.s === "checking";
  return (
    <button className="plan" onClick={onClick}>
      <div className="row">
        <Heading p={p} />
        <span className={"status " + (warn ? "amber" : f.waiting ? "blue" : "green")}>
          {f.title}
          <ChevronRight size={16} />
        </span>
      </div>
      <div className="row numbers">
        <b>{f.qty}</b>
        <span>
          {f.s === "checking" ? "上次试算" : f.closed ? "原入场" : f.waiting ? "挂单价" : "入场"} {f.e}
        </span>
      </div>
      <div className="hint">
        {warn ? <TriangleAlert size={15} /> : f.waiting ? <Clock3 size={15} /> : <ShieldCheck size={15} />}
        <span>
          {!warn && !f.closed && "止损 " + f.sl + " · "}
          {f.next}
        </span>
      </div>
    </button>
  );
}
function Chart({ p, choose }) {
  const [a, b] = p.anchors;
  const y = (i) => 125 - i * 2.5 - offset(i) * 1.25;
  const x = (i) => 12 + i * 13.6,
    flip = (v) => (p.buy ? 160 - v : v);
  const line = (i) => flip(y(a) + ((y(b) - y(a)) * (i - a)) / (b - a));
  const points = [28, 40, 35, 22, 10, 21, 31, 34, 50, 40, 28, 19, 11, 19, 28, 33, 40, 30, 35, 42];
  return (
    <svg
      className="chart"
      viewBox="0 0 350 181"
      role="img"
      aria-label="示意 K 线和两个趋势线锚点"
      onClick={
        choose
          ? (e) => {
              const rect = e.currentTarget.getBoundingClientRect();
              choose(
                Math.min(
                  18,
                  Math.max(0, Math.round((((e.clientX - rect.left) / rect.width) * 350 - 12) / 13.6)),
                ),
              );
            }
          : undefined
      }
    >
      {[25, 65, 105, 145].map((v) => (
        <path key={v} stroke="var(--line)" strokeDasharray="3 4" d={"M0 " + v + "H350"} />
      ))}
      {points.map((h, i) => {
        let v = flip(y(i) - h),
          u = flip(y(i) - (points[i - 1] ?? 20) + 3);
        return (
          <g key={i} stroke={v < u ? "var(--green)" : "var(--red)"}>
            <path d={"M" + x(i) + " " + flip(y(i)) + "V" + flip(y(i) - Math.max(h, points[i - 1] ?? 20) - 7)} />
            <path strokeWidth="7" d={"M" + x(i) + " " + u + "V" + v} />
          </g>
        );
      })}
      <path
        stroke="var(--blue)"
        strokeWidth="2"
        fill="none"
        d={"M" + x(0) + " " + line(0) + "L" + x(20) + " " + line(20)}
      />
      {[a, b].map((i, j) => (
        <g key={i}>
          <circle cx={x(i)} cy={line(i)} r="5" stroke="var(--blue)" strokeWidth="2" fill="var(--card)" />
          <text x={x(i) - 4} y={line(i) + (p.buy ? -11 : 19)} fill="var(--blue)" fontWeight="700">
            {j ? "B" : "A"}
          </text>
        </g>
      ))}
      <rect
        x="288"
        y={Math.max(12, Math.min(145, line(20))) - 11}
        width="62"
        height="22"
        rx="4"
        fill="var(--brand)"
      />
      <text x="319" textAnchor="middle" fill="white" y={Math.max(12, Math.min(145, line(20))) + 4}>
        {price(target(p))}
      </text>
      {[0, 5, 10, 15, 20].map((i) => (
        <text key={i} x={x(i) - 10} y="175" fill="var(--dim)">
          {i === 20 ? "当前" : "−" + (20 - i) + " 柱"}
        </text>
      ))}
    </svg>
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
function Edit({ p, patch, open }) {
  const parts = sizes(p);
  return (
    <>
      <section>
        <div className="row">
          <Heading p={p} />
          <div className="seg">
            {[true, false].map((b) => (
              <button
                key={String(b)}
                aria-pressed={b === p.buy}
                onClick={() =>
                  patch({
                    buy: b,
                    ...Object.fromEntries(
                      ["sl", "be", "tp"]
                        .filter((k) => p[k] === defaults(p.buy)[k])
                        .map((k) => [k, defaults(b)[k]]),
                    ),
                  })
                }
              >
                {b ? "做多" : "做空"}
              </button>
            ))}
          </div>
        </div>
        <button className="pair link" onClick={open}>
          趋势线突破 · {p.frame}
          <span>
            调整锚点 <ChevronRight size={16} />
          </span>
        </button>
        <Chart p={p} />
        <Pair k="预计挂单价">
          {p.buy ? "Buy Stop" : "Sell Stop"} · {price(target(p))}
        </Pair>
      </section>
      <section>
        <Input label="总手数" value={p.lots} set={(lots) => patch({ lots })} />
        <Input label="拆分份数" value={p.parts} integer set={(parts) => patch({ parts })} />
        {parts.length > 0 && (
          <p className="sub">
            {parts.length < +p.parts ? "按最小手数减至 " : ""}
            {parts.length} 票 · {parts.join(" + ")} 手
          </p>
        )}
        <Input label="初始止损" value={p.sl} set={(sl) => patch({ sl })} />
      </section>
      <section>
        <Toggle label="到价移至保本" on={p.protect} toggle={() => patch({ protect: !p.protect })} />
        {p.protect && (
          <>
            <Input label="保本触发价" value={p.be} set={(be) => patch({ be })} />
            <p className="sub">{p.buy ? "Bid 上升" : "Ask 下降"}至此价，逐票移至实际开仓价。</p>
          </>
        )}
        <Toggle label="固定止盈" on={p.profit} toggle={() => patch({ profit: !p.profit })} />
        {p.profit && <Input label="券商止盈价" value={p.tp} set={(tp) => patch({ tp })} />}
      </section>
      <p>长期有效 · 持仓管理至全平。示例账户仅演示 EURUSD，切换方向后请核对价格。</p>
    </>
  );
}
function Review({ p }) {
  const f = sizes(p);
  return (
    <>
      <section>
        <Heading p={p} />
        <p>模拟账户 · 趋势线突破 · 长期挂单</p>
        <Pair k="目标试算">
          {p.buy ? "Buy Stop" : "Sell Stop"} {price(target(p))}
        </Pair>
        <Pair k="总手数">
          {p.lots} 手 · {f.length} 票
        </Pair>
        <Pair k="逐票手数">{f.join(" / ")}</Pair>
        <Pair k="固定止损">{p.sl}</Pair>
        <Pair k="到价保本">{p.protect ? (p.buy ? "Bid ≥ " : "Ask ≤ ") + p.be : "未启用"}</Pair>
        <Pair k="逐票止盈">{p.profit ? p.tp + " · 全部余仓" : "未设置"}</Pair>
      </section>
      <section>
        <h3>风险试算</h3>
        <Pair k="止损价差风险">{usd(risk(p))}</Pair>
        <Pair k="示例费用">{usd(+p.lots * 8)}</Pair>
        <Pair k="预计合计">
          <span className="blue">{usd(risk(p) + p.lots * 8)}</span>
        </Pair>
        <p>
          示例单步上限 30 USD · 账户上限 50 USD。滑点可能扩大损失。{p.protect ? "保本不含手续费和隔夜费。" : ""}
        </p>
      </section>
      <section>
        <h3>启动后</h3>
        <p>每根 {p.frame} 收盘后复核挂单。首票成交即停止滚动，余单继续核对，不自动补挂或撤销。</p>
        <p>断线期间原挂单仍可能成交，改价和保本可能延迟。持仓管理至全平。</p>
      </section>
    </>
  );
}
function Detail({ p, open }) {
  const f = facts(p),
    warn = f.unknown || f.offline || f.partial || f.s === "checking";
  if (f.s === "checking")
    return (
      <>
        <section>
          <div className="row">
            <Heading p={p} />
            <b className="amber">{f.title}</b>
          </div>
          <h2>{f.qty}</h2>
          <div className="callout caution">
            <Clock3 size={18} />
            <div>
              <b>缺少最近一根 H1 收盘柱</b>
              <p>最新已核实至 08:00 · UTC+8。正在补齐 09:00 收盘数据，恢复后自动复核。</p>
            </div>
          </div>
          <Pair k="上次试算">{f.e}</Pair>
          <Pair k="券商挂单">0 票</Pair>
          <Pair k="入场保护">计划止损 {p.sl}</Pair>
          <p>核验通过前不会挂单。若已越过目标价，等待重新满足，不追市价。</p>
        </section>
        <section>
          <h3>过程记录</h3>
          <div className="event">
            <small>09:00</small>等待行情源补齐
          </div>
          <div className="event">
            <small>08:59</small>计划已批准
          </div>
        </section>
      </>
    );
  const events = [
    ["08:59", "计划已批准"],
    ["09:01", "券商确认 " + f.n + " 票挂单，逐票附止损"],
  ];
  if (p.frame === "H1") events.push(["10:00", "换柱复核 · 券商已确认 " + f.e]);
  if (!f.waiting)
    events.push(["10:02", f.partial ? "首票成交，已发出余单提醒" : "成交 " + p.lots + " 手，已接管"]);
  if (f.unknown || f.safe || (f.closed && p.protect))
    events.push(["10:10", f.unknown ? "修改已派发，未收到回执" : "逐票核实保本止损"]);
  if (f.offline) events.push(["10:04", "连接中断，开始自动重连"]);
  if (f.closed) events.push(["11:28", p.profit ? "券商止盈，已核清全部订单" : "手动平仓，已核清全部订单"]);
  return (
    <>
      <section>
        <div className="row">
          <Heading p={p} />
          <b className={warn ? "amber" : f.waiting ? "blue" : "green"}>{f.title}</b>
        </div>
        <h2>{f.qty}</h2>
        <div className={"callout " + (warn ? "caution" : "")}>
          {warn ? <TriangleAlert size={18} /> : <ShieldCheck size={19} />}
          <div>
            <b>{f.proof}</b>
            <p>{f.next}</p>
          </div>
        </div>
        {f.unknown && <p>在终端查看原票的实际止损，再与原指令核对。结果确认前，其他已授权的保护仍继续。</p>}
        {f.offline && <p>连接恢复后先核对券商快照。无需手动重启计划。</p>}
        {f.partial && <p>已成交部分继续管理。余单保留在券商，后续成交也会接管。</p>}
        {f.waiting && <Chart p={p} />}
        <Pair k={f.waiting ? "券商挂单价" : "实际入场价"}>{f.e}</Pair>
        <Pair k={f.closed ? "初始止损" : f.unknown ? "申请止损" : f.offline ? "上次止损" : "券商止损"}>
          {f.unknown ? f.e + " · 未核实" : f.sl}
        </Pair>
        {!f.closed && <Pair k="到价保本">{p.protect ? (p.buy ? "Bid ≥ " : "Ask ≤ ") + p.be : "未启用"}</Pair>}
        <Pair k="固定止盈">{p.profit ? p.tp : "未设置"}</Pair>
        <button className="pair link" onClick={open}>
          {f.unknown ? "核对原指令" : "逐票核对"}
          <span>
            {f.n} 票 <ChevronRight size={16} />
          </span>
        </button>
      </section>
      <section>
        <h3>
          过程记录 <small>示例时间 · UTC+8</small>
        </h3>
        {events.reverse().map(([t, msg]) => (
          <div key={t} className="event">
            <small>{t}</small>
            {msg}
          </div>
        ))}
      </section>
      {f.safe && <p>止损已移至实际开仓价。滑点、手续费及隔夜费仍可能产生亏损。</p>}
    </>
  );
}
function Tickets({ p }) {
  const f = facts(p);
  return (
    <>
      <section>
        <Heading p={p} />
        <p>
          {f.qty} · {f.title}
        </p>
        {f.unknown && (
          <div className="callout caution">保本指令 #DEMO-07 · 未收到回执，待核对原票。请勿重复提交。</div>
        )}
      </section>
      {f.parts.map((lot, i) => {
        const pending = f.waiting || (f.partial && i > 0);
        return (
          <section key={i}>
            <div className="row">
              <b>
                示例票 0{i + 1} · {lot} 手
              </b>
              <span className="blue">
                {pending ? "已挂单" : f.closed ? "已平仓" : f.offline ? "上次在仓" : "已成交"}
              </span>
            </div>
            <Pair k={pending ? "挂单价" : "开仓价"}>{f.e}</Pair>
            <Pair k={f.closed ? "初始止损" : "当前止损"}>{f.offline || f.unknown ? "待核实" : f.sl}</Pair>
            {p.profit && <Pair k="止盈价">{f.unknown || f.offline ? "待核实" : p.tp}</Pair>}
          </section>
        );
      })}
    </>
  );
}
function App() {
  const initial = scenes.find(([s]) => s === params.get("scene"))?.[0] ?? "list";
  const [light, theme] = useState(params.has("light")),
    [big, font] = useState(params.has("big"));
  const [screen, go] = useState(initial),
    [draft, set] = useState(model),
    [active, select] = useState({ ...model, stage: initial });
  const [added, store] = useState(
      ["list", "edit", "review"].includes(initial) ? null : { ...model, stage: initial },
    ),
    [rows, setRows] = useState(samples),
    [line, temp] = useState(model),
    [anchor, which] = useState(0);
  const pane = useRef(null),
    pos = useRef(0),
    editPos = useRef(0);
  const detail = !["list", "edit", "chart", "review", "tickets"].includes(screen);
  const current = screen === "tickets" ? active.stage : screen === "chart" ? "edit" : screen;
  const planList = added ? [added, ...rows] : rows;
  const groups = [
    ["需要处理", (p) => p.stage === "unknown"],
    ["正在值守", (p) => !["unknown", "closed"].includes(p.stage)],
    ["已结束", (p) => p.stage === "closed"],
  ];
  const patch = (values) => set({ ...draft, ...values });
  function navigate(s) {
    if (s === "list") {
      go(s);
      return;
    }
    if (s === "edit" || s === "review") {
      set(model);
      editPos.current = 0;
      go(s);
      return;
    }
    const p = { ...model, stage: s };
    pos.current = 0;
    select(p);
    store(p);
    go(s);
  }
  function advance(s) {
    const p = { ...(screen === "review" ? draft : active), stage: s };
    select(p);
    if (screen !== "review" && rows.includes(active)) setRows(rows.map((row) => (row === active ? p : row)));
    else store(p);
    pos.current = 0;
    go(s);
  }
  useLayoutEffect(() => {
    pane.current.scrollTop = screen === "list" ? pos.current : screen === "edit" ? editPos.current : 0;
  }, [screen, active]);
  const error = issue(draft),
    next = {
      checking: "waiting",
      waiting: "held",
      partial: "held",
      held: active.protect ? "safe" : "closed",
      safe: "closed",
      offline: "held",
      unknown: "safe",
    }[screen];
  const back = () => go({ review: "edit", chart: "edit", tickets: active.stage }[screen] ?? "list");
  const title =
    { list: "交易计划", edit: "新建计划", chart: "趋势线锚点", review: "审阅计划", tickets: "逐票核对" }[
      screen
    ] ?? "计划详情";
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
          pane.current.scrollTop = 0;
          setRows(samples);
          store(null);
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
            v2.14.0 预览 <ChevronDown size={15} />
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
        <article className={big ? "big" : ""} data-screen={screen}>
          <header>
            {screen !== "list" && (
              <button aria-label="返回" onClick={back}>
                <ArrowLeft />
              </button>
            )}
            <div className="title">{title}</div>
            {screen === "list" ? (
              <>
                <span className={"account " + (added?.stage === "offline" ? "stale" : "")}>
                  <i />
                  模拟账户
                </span>
                <button
                  aria-label="新建计划"
                  className="blue"
                  onClick={() => {
                    pos.current = pane.current.scrollTop;
                    navigate("edit");
                  }}
                >
                  <Plus size={26} />
                </button>
              </>
            ) : (
              <small>模拟账户</small>
            )}
          </header>
          <div ref={pane} className="scroll">
            {screen === "list" && (
              <>
                {groups.map(([name, filter]) => {
                  const rows = planList.filter(filter);
                  return rows.length ? (
                    <div key={name}>
                      <div className="group">
                        <b>
                          {name} <small>{rows.length}</small>
                        </b>
                        {name === "正在值守" && (
                          <span>
                            <Radio size={15} /> {added?.stage === "offline" ? "连接恢复中" : "示例快照"}
                          </span>
                        )}
                      </div>
                      <section className="rows">
                        {rows.map((p, i) => (
                          <Plan
                            p={p}
                            key={i}
                            onClick={() => {
                              pos.current = pane.current.scrollTop;
                              select(p);
                              go(p.stage);
                            }}
                          />
                        ))}
                      </section>
                    </div>
                  ) : null;
                })}
                <p className="footnote">模拟演示 · 数据仅在本页有效</p>
              </>
            )}
            {screen === "edit" && (
              <Edit
                p={draft}
                patch={patch}
                open={() => {
                  editPos.current = pane.current.scrollTop;
                  temp(draft);
                  which(0);
                  go("chart");
                }}
              />
            )}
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
                      {Array.from({ length: 19 }, (_, j) => j)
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
            {screen === "review" && <Review p={draft} />}
            {detail && <Detail p={active} open={() => go("tickets")} />}
            {screen === "tickets" && <Tickets p={active} />}
          </div>
          {screen === "edit" && (
            <footer>
              {error && (
                <p role="alert" className="amber">
                  {error}
                </p>
              )}
              <button
                className="primary"
                disabled={!!error}
                onClick={() => {
                  editPos.current = pane.current.scrollTop;
                  go("review");
                }}
              >
                审阅计划 <ArrowRight size={18} />
              </button>
            </footer>
          )}
          {screen === "chart" && (
            <footer>
              <button
                className="primary"
                onClick={() => {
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
              <button className="primary" onClick={() => advance("waiting")}>
                模拟批准并启动
              </button>
            </footer>
          )}
          {detail && (
            <footer className="demo">
              <button onClick={() => go("list")}>回到列表</button>
              {next && (
                <button className="blue" onClick={() => advance(next)}>
                  <Play size={15} />
                  演示
                  {
                    {
                      checking: "行情恢复",
                      waiting: "成交",
                      partial: "余单成交",
                      held: active.protect ? "保本" : "平仓",
                      safe: "平仓",
                      offline: "重连成功",
                      unknown: "核实成功",
                    }[screen]
                  }
                </button>
              )}
            </footer>
          )}
        </article>
      </div>
    </main>
  );
}
createRoot(document.getElementById("root")).render(<App />);
