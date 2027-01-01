import { useState, useEffect, useRef } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  ArrowLeft,
  ArrowLeftRight,
  ArrowDownRight,
  ArrowUpRight,
  Bell,
  BookOpen,
  CandlestickChart,
  ChevronRight,
  ChevronDown,
  CircleCheck,
  Clock3,
  Ellipsis,
  History,
  Layers,
  ListChecks,
  LogIn,
  LogOut,
  Moon,
  Plus,
  ShieldCheck,
  Sun,
  Type,
  X,
  SlidersHorizontal,
  Wallet,
  ScanLine,
  Info,
  PanelLeft,
} from "lucide-react";
const { plans, capture, bars, times } = SNAPSHOT;
const money = (n) => (n > 0 ? "+" : "") + (n / 100).toFixed(2);
const lot = (n) => (n / 100).toFixed(2);
const px = (n) => n.toFixed(5);
const net = ([, p, c, s]) => p + c + s;
const total = (a, f) => a.reduce((s, v) => s + f(v), 0);
const items = plans.map((p, i) => {
  const wait = p.phase === "pending",
    safe = p.phase === "managed",
    size = p.tickets.length;
  return {
    ...p,
    i,
    size,
    wait,
    safe,
    symbol: wait ? "USDCAD" : "EURUSD",
    title: wait ? "趋势线挂单" : safe ? "空头保护" : "空头持仓",
    status: wait ? "已挂单" : safe ? "已移至保本" : "固定止损",
    pnl: total(p.tickets, net),
    lots: lot(total(p.tickets, (t) => t[0])),
    unit: wait ? "票" : "笔",
  };
});
function Icon({ icon: I, name, onClick, active }) {
  return (
    <button className="icon" aria-label={name} title={name} aria-pressed={active} onClick={onClick}>
      <I size={19} />
    </button>
  );
}
function Pair({ p }) {
  return (
    <div className="pair">
      <strong>{p.symbol}</strong>
      <b className={p.wait ? "gain" : "loss"}>
        {p.wait ? <ArrowUpRight /> : <ArrowDownRight />}
        {p.wait ? "多" : "空"}
      </b>
      {p.wait && <small>H1</small>}
    </div>
  );
}
function Status({ p }) {
  return (
    <span className={"status " + (p.wait ? "blue" : "gain")}>
      {p.wait ? <Clock3 /> : <ShieldCheck />}
      {p.status}
    </span>
  );
}
function Profit({ n }) {
  return <b className={n >= 0 ? "gain" : "loss"}>{money(n)}</b>;
}
function Row({ icon: I, title, value, hint, onClick, tone = "", open }) {
  return (
    <button className="row" aria-expanded={open} onClick={onClick}>
      <I size={18} className={tone} />
      <span>
        {title}
        {hint && <small>{hint}</small>}
      </span>
      <span className={"value " + tone}>{value}</span>
      <ChevronRight size={16} />
    </button>
  );
}
function Facts({ values }) {
  return (
    <dl>
      {values.map(([k, v]) => (
        <div className="spread" key={k}>
          <dt>{k}</dt>
          <dd>{v}</dd>
        </div>
      ))}
    </dl>
  );
}
function List({ go, filter, setFilter }) {
  const displayed = items.filter((p) => !filter || (filter === 2) === p.wait);
  return (
    <>
      <header className="account">
        <button onClick={() => go("account")}>
          <strong>
            模拟账户 <ChevronDown size={16} />
          </strong>
          <small>
            <i className="dot" />
            MT4 模拟 <em>USD</em> <span>12-31 17:34 快照</span>
          </small>
        </button>
        <Icon icon={Info} name="状态说明" onClick={() => go("account")} />
        <Icon icon={Plus} name="新建计划" onClick={() => go("new")} />
      </header>
      <nav>
        {["概览", "计划", "订单", "历史"].map((s, i) => (
          <button
            key={s}
            aria-current={i === 1 ? "page" : undefined}
            onClick={() => (i === 1 ? setFilter(0) : go(["account", "", "orders", "events"][i]))}
          >
            {s}
          </button>
        ))}
      </nav>
      <div className="scroll">
        <div className="spread heading">
          <h3>
            正在值守 <small>5</small>
          </h3>
          <button className="link" onClick={() => go("account")}>
            <ShieldCheck size={15} />8 笔持仓均有止损
            <ChevronRight size={14} />
          </button>
        </div>
        <div className="filters">
          {["全部 5", "持仓 4", "挂单 1"].map((v, i) => (
            <button key={v} aria-pressed={i === filter} onClick={() => setFilter(i)}>
              {v}
            </button>
          ))}
          <small>净浮盈亏 · USD</small>
        </div>
        {displayed.map((p) => (
          <button className="plan" key={p.i} onClick={() => go("plan", p.i)}>
            <div className="spread">
              <Pair p={p} />
              <Status p={p} />
            </div>
            <div className="spread">
              <span>
                {p.wait ? "趋势线挂单" : "持仓"} <b>{p.lots}</b> 手 <i>·</i> {p.size} {p.unit}
              </span>
              {p.wait ? <b className="blue">18:00 复核</b> : <Profit n={p.pnl} />}
            </div>
            <small>
              <span>
                {p.wait ? "挂单" : "入场"} {px(p.entry)}
              </span>
              <i />
              <span>止损 {px(p.sl)}</span>
              <ChevronRight size={15} />
            </small>
          </button>
        ))}
      </div>
      <footer className="nav">
        {[ListChecks, CandlestickChart, ArrowLeftRight, Bell, Ellipsis].map((I, i) => (
          <button
            key={i}
            disabled={i !== 2}
            aria-current={i === 2 ? "page" : undefined}
            onClick={() => setFilter(0)}
          >
            <I size={19} />
            {["自选", "图表", "交易", "告警", "更多"][i]}
          </button>
        ))}
      </footer>
    </>
  );
}
function Chart({ p }) {
  const data = bars.slice(-36),
    low = Math.min(...data.map((c) => c[2]), p.sl),
    high = Math.max(...data.map((c) => c[1]), p.entry);
  const y = (v) => 19 + ((high - v) / (high - low)) * 96,
    x = (i) => 5 + i * 6.4;
  const a = data.length - 20,
    b = data.length - 1;
  return (
    <svg role="img" aria-label="USDCAD H1 已收盘走势、趋势线与券商价位" viewBox="0 0 320 128" className="chart">
      {[25, 52, 79, 106].map((t) => (
        <path key={t} d={"M0 " + t + "H320"} stroke="var(--line)" />
      ))}
      {data.map(([o, h, l, c], i) => (
        <g key={i} color={c >= o ? "var(--green)" : "var(--red)"}>
          <path d={"M" + x(i) + " " + y(h) + "V" + y(l)} stroke="currentColor" />
          <rect
            fill="currentColor"
            x={x(i) - 2}
            y={Math.min(y(o), y(c))}
            width="4"
            height={Math.max(1, Math.abs(y(o) - y(c)))}
          />
        </g>
      ))}
      <path
        d={"M" + x(a) + " " + y(data[a][1]) + "L" + x(b) + " " + y(data[b][1])}
        stroke="var(--blue)"
        strokeWidth="2"
      />
      {[a, b].map((j, i) => (
        <g key={j} fill="var(--blue)">
          <circle cx={x(j)} cy={y(data[j][1])} r="3" />
          <text x={x(j) - 4} y={y(data[j][1]) - 7}>
            {i ? "B" : "A"}
          </text>
        </g>
      ))}
      {[p.entry, p.sl].map((price, i) => (
        <g fill={i ? "var(--red)" : "var(--blue)"} key={i}>
          <path d={"M0 " + y(price) + "H235"} stroke={i ? "var(--red)" : "var(--blue)"} strokeDasharray="4 3" />
          <text x="239" y={y(price) + 4}>
            {i ? "止损" : "挂单"} {px(price)}
          </text>
        </g>
      ))}
    </svg>
  );
}
function Rules({ p, go }) {
  const [open, setOpen] = useState(-1);
  const rules = [
    [
      LogIn,
      "入场",
      p.wait ? "H1 趋势线 · Buy Stop" : (p.safe ? "来源计划 · " : "") + px(p.entry) + " · " + p.lots + " 手",
      p.wait ? "已挂单" : "已成交",
      p.wait ? "blue" : "gain",
    ],
    [
      ShieldCheck,
      "保护",
      p.safe ? "止损已移至入场价" : p.wait ? "初始止损随挂单提交" : "仅保留券商止损",
      p.safe ? "已执行" : px(p.sl),
      "gain",
    ],
    [Layers, "加仓", null, "未设置", ""],
    [LogOut, "平仓", null, "未设置", ""],
  ];
  return (
    <>
      <div className="spread section">
        <h3>计划规则</h3>
        <small>当前 v{p.v}</small>
      </div>
      <div className="card">
        {rules.map(([I, title, hint, value, tone], i) => (
          <div className="rule" key={i}>
            <Row
              icon={I}
              title={title}
              hint={hint}
              value={value}
              tone={tone}
              open={open === i}
              onClick={() => setOpen(open === i ? -1 : i)}
            />
            {open === i && (
              <div className="proof">
                {
                  [
                    p.wait
                      ? "Ask 触及上方挂单价后由券商执行。仅部分成交时，停止补挂和滚动，通知人工处理。"
                      : p.safe
                        ? "本计划接管已有持仓，开仓归属来源计划。"
                        : "首仓已成交，当前计划不会重复入场。",
                    p.wait
                      ? "按 H1 当前低点减去 0.3 × ATR14 计算初始止损。成交后未设动态保护。"
                      : p.safe
                        ? "券商止损等于开仓价。实际盈亏仍受手续费、隔夜费和滑点影响。"
                        : "券商已设止损。当前计划不会自动移动止损。",
                    "本计划没有自动加仓规则。",
                    "未设置自动平仓规则，券商止损仍有效。",
                  ][i]
                }
                <button
                  className="link"
                  onClick={() => go(i === 0 && p.wait ? "chart" : i < 2 ? "tickets" : "version")}
                >
                  {i === 0 && p.wait ? "查看趋势线" : i < 2 ? "逐票查看" : "查看版本"}
                  <ChevronRight size={15} />
                </button>
              </div>
            )}
          </div>
        ))}
      </div>
    </>
  );
}
function Detail({ p, go }) {
  return (
    <>
      <div className="hero">
        <div className="focus">
          <div className="spread">
            <b className="blue kicker">
              <i className="dot" /> {p.wait ? "下一步" : "持仓 " + p.size + " 笔"}
            </b>
            <Status p={p} />
          </div>
          <h2>{p.wait ? "等待触价买入" : "止损 " + px(p.sl)}</h2>
          <p>
            {p.wait
              ? "Ask ≥ " + px(p.entry) + " · 长期有效（GTC）"
              : p.safe
                ? "与入场价一致 · 持续管理至全部平仓"
                : "高于入场价 " + ((p.sl - p.entry) * 10000).toFixed(1) + " pip · 不自动移动"}
          </p>
          {p.wait && (
            <button className="graph" onClick={() => go("chart")}>
              <Chart p={p} />
              <div className="spread">
                <small>H1 已收盘 · 18:00 换柱复核</small>
                <ScanLine size={16} />
              </div>
            </button>
          )}
        </div>
        <button className="metrics" onClick={() => go("tickets")}>
          <span>
            <small>{p.wait ? "已挂 3 / 3 票" : "持仓合计"}</small>
            <b>{p.lots} 手</b>
          </span>
          <span>
            <small>{p.wait ? "有效止损" : "入场均价"}</small>
            <b>{px(p.wait ? p.sl : p.entry)}</b>
          </span>
          <span>
            <small>{p.wait ? "已成交" : "净浮盈亏 · USD"}</small>
            {p.wait ? <b>0 手</b> : <Profit n={p.pnl} />}
          </span>
          <ChevronRight size={15} />
        </button>
      </div>
      <button className="verify" onClick={() => go("tickets")}>
        <CircleCheck size={15} />
        {p.wait ? "3 票挂单均带止损" : "券商止损已核实 · " + p.size + " / " + p.size + " 笔"}
        <small>17:34 核实</small>
        <ChevronRight size={14} />
      </button>
      <Rules p={p} go={go} />
      <div className="card more">
        <Row icon={History} title="过程记录" value="依据与回执" onClick={() => go("log")} />
        <Row icon={BookOpen} title="交易思路与版本" value={"v" + p.v} onClick={() => go("version")} />
      </div>
    </>
  );
}
function Tickets({ p, go }) {
  const [index, set] = useState(0);
  return (
    <>
      <div className="hero focus">
        <div className="spread">
          <Pair p={p} />
          <Status p={p} />
        </div>
        <h2>
          {p.wait ? "挂单" : "持仓"} {p.lots} 手
        </h2>
        <p>
          {p.size} {p.unit} · {p.wait ? "0 手成交 · 长期有效" : "净浮盈亏 " + money(p.pnl) + " USD"}
        </p>
        <Facts
          values={[
            [p.wait ? "挂单价" : "入场价", px(p.entry)],
            ["统一止损", px(p.sl)],
            ["止盈", "均未设置"],
          ]}
        />
      </div>
      <div className="spread section">
        <h3>逐票核对</h3>
        <small>12-31 17:34</small>
      </div>
      <div className="card">
        {p.tickets.map(([q, g, c, s], i) => (
          <div className="rule" key={i}>
            <Row
              icon={p.wait ? Clock3 : ShieldCheck}
              tone={p.wait ? "blue" : "gain"}
              title={"第 " + (i + 1) + " 票 · " + lot(q) + " 手"}
              value={p.wait ? "已挂单" : <Profit n={g + c + s} />}
              hint={"止损 " + px(p.sl)}
              open={index === i}
              onClick={() => set(i === index ? -1 : i)}
            />
            {index === i && (
              <Facts
                values={[
                  [p.wait ? "买入挂单" : "卖出成交", px(p.entry)],
                  ...(p.wait
                    ? [
                        ["有效期", "长期有效"],
                        ["订单类型", "Buy Stop"],
                      ]
                    : [
                        ["毛浮盈亏", money(g)],
                        ["手续费", money(c)],
                        ["隔夜费", money(s)],
                      ]),
                  ["来源", p.safe ? "来源计划开仓" : "本计划入场"],
                ]}
              />
            )}
          </div>
        ))}
      </div>
      <div className="card more">
        <Row icon={History} title="过程记录" value="关键事件" onClick={() => go("log")} />
      </div>
    </>
  );
}
const title = {
  tickets: "券商订单",
  log: "过程记录",
  chart: "趋势线与挂单",
  version: "交易思路与版本",
  account: "模拟账户概览",
  new: "新建计划",
  orders: "关联订单",
  events: "近期记录",
  manage: "计划管理",
  rules: "调整计划",
};
function Sub({ page, p, go }) {
  if (page === "tickets") return <Tickets p={p} go={go} />;
  if (page === "log")
    return (
      <>
        <Pair p={p} />
        <h3 className="section">关键事件 · UTC+8</h3>
        <div className="card log">
          {[...times[p.i], ["12-31 17:34", p.wait ? "券商快照确认 3 票挂单" : p.size + " 笔持仓止损均有效"]]
            .reverse()
            .map(([t, e], i) => (
              <div key={i}>
                <small>{t}</small>
                <b>{e}</b>
              </div>
            ))}
        </div>
        <button className="link" onClick={() => go("tickets")}>
          查看券商快照
          <ChevronRight size={16} />
        </button>
      </>
    );
  if (page === "chart")
    return (
      <>
        <div className="card focus">
          <div className="spread">
            <Pair p={p} />
            <Status p={p} />
          </div>
          <Chart p={p} />
          <small>已收盘 H1 · 自建行情 · 非实时 Ask</small>
          <Facts
            values={[
              ["高点 A", px(bars.at(-20)[1])],
              ["高点 B", px(bars.at(-1)[1])],
              ["券商挂单", px(p.entry)],
              ["回执止损", px(p.sl)],
              ["下次换柱", "12-31 18:00"],
            ]}
          />
        </div>
        <h3 className="section">滚动规则</h3>
        <div className="card focus">
          <p>沿 H1 趋势线更新买入挂单。止损取当前 H1 低点减去 0.3 × ATR14。</p>
          <p>本次快照未提供当前 Ask，无法计算距触发价的距离。撤换确认前，原单仍可能成交。</p>
        </div>
      </>
    );
  if (page === "account")
    return (
      <>
        <div className="hero focus">
          <b>MT4 模拟 · USD</b>
          <h2>5 个计划正在值守</h2>
          <p>12-31 17:34 · UTC+8 · 只读快照</p>
          <Facts
            values={[
              ["需要处理", "0"],
              ["已结束", "0"],
              ["持仓", "4 个计划 · 8 笔"],
              ["已挂单", "1 个计划 · 3 票"],
              ["持仓净浮盈亏", <Profit n={total(items, (p) => p.pnl)} />],
            ]}
          />
        </div>
        <div className="card more">
          <Row icon={Wallet} title="关联订单" value="11 票" onClick={() => go("orders")} />
          <Row icon={History} title="近期记录" value="5 个计划" onClick={() => go("events")} />
        </div>
        <p>固定止损由券商执行。已移至保本表示止损等于入场价，实际盈亏还受交易费用和滑点影响。</p>
      </>
    );
  if (page === "events" || page === "orders")
    return (
      <>
        <small>仅展示这 5 个计划 · 12-31 快照</small>
        <div className="card more">
          {items.map((x) => (
            <Row
              key={x.i}
              icon={page === "events" ? History : Wallet}
              title={x.symbol + " · " + x.lots + " 手"}
              hint={(x.wait ? "挂单 " : "入场 ") + px(x.entry)}
              value={page === "events" ? "过程记录" : x.size + " " + x.unit}
              onClick={() => go(page === "events" ? "log" : "tickets", x.i)}
            />
          ))}
        </div>
      </>
    );
  if (page === "new")
    return (
      <div className="card focus">
        <h3>新建计划</h3>
        <p>本次预览仅展示已有计划，不创建交易草稿。</p>
      </div>
    );
  if (page === "version")
    return (
      <div className="hero focus">
        <Pair p={p} />
        <Facts
          values={[
            ["原标题", p.symbol + " · " + (p.wait ? "买入挂单" : p.safe ? "空头保护" : "卖出挂单")],
            ["生效版本", "v" + p.v],
            ["当前状态", p.status],
            ["入场来源", p.safe ? "来源计划" : "本计划"],
            ["值守期限", p.wait ? "挂单长期有效" : "管理至全部平仓"],
          ]}
        />
        <p>此快照仅展示生效版本。</p>
      </div>
    );
  return (
    <>
      <div className="hero focus">
        <Pair p={p} />
        <p>
          {page === "rules"
            ? "调整前核对当前规则。预览未开放编辑与提交。"
            : "只读预览，不会修改计划或发送交易指令。"}
        </p>
      </div>
      {page === "rules" ? (
        <Rules p={p} go={go} />
      ) : (
        <div className="card more">
          <Row icon={SlidersHorizontal} title="调整计划" value={"v" + p.v} onClick={() => go("rules")} />
          <Row icon={BookOpen} title="生效版本" onClick={() => go("version")} />
          <Row icon={History} title="过程记录" onClick={() => go("log")} />
        </div>
      )}
    </>
  );
}
const params = new URLSearchParams(location.search);
const initial = Number(params.get("plan")) - 1;
function App() {
  const [stack, update] = useState(initial >= 0 && items[initial] ? [["plan", initial]] : []);
  const [filter, setFilter] = useState(0),
    [light, L] = useState(params.has("light")),
    [big, B] = useState(params.has("big"));
  const [old, O] = useState(false),
    [menu, M] = useState(false),
    [tail, T] = useState(false);
  const [page, id] = stack.at(-1) ?? ["list", -1],
    p = items[id];
  const ref = useRef(null),
    pos = useRef({}),
    app = useRef(null);
  const save = () => {
    pos.current[stack.length] = app.current.querySelector(".scroll").scrollTop;
  };
  const [restore, setRestore] = useState(false);
  useEffect(() => {
    if (restore) app.current.querySelector(".scroll").scrollTop = pos.current[stack.length] || 0;
  }, [stack, restore]);

  const go = (key, n = id) => {
    save();
    setRestore(false);
    update([...stack, [key, n]]);
    T(false);
    O(false);
  };
  const select = (n) => {
    if (n === id) app.current.querySelector(".scroll").scrollTop = 0;
    setRestore(false);
    update(n < 0 ? [] : [["plan", n]]);
    O(false);
    M(false);
    T(false);
    if (n < 0) setFilter(0);
  };
  const back = () => {
    if (menu) M(false);
    else if (old) O(false);
    else if (stack.length) {
      setRestore(true);
      update(stack.slice(0, -1));
    }
    T(false);
  };
  useEffect(() => {
    const key = (e) => {
      if (e.key === "Escape" && !menu) back();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });
  useEffect(() => {
    if (menu) ref.current?.showModal();
    else ref.current?.close();
  }, [menu]);
  const controls = (
    <>
      <Icon icon={light ? Moon : Sun} name={light ? "深色" : "浅色"} onClick={() => L(!light)} />
      <Icon icon={Type} name="大字号" active={big} onClick={() => B(!big)} />
    </>
  );
  const scenes = (
    <div className="scenes">
      <button aria-pressed={!p} onClick={() => select(-1)}>
        <ListChecks />
        计划列表
        <ChevronRight />
      </button>
      {items.map((x) => (
        <button key={x.i} onClick={() => select(x.i)} aria-pressed={id === x.i}>
          <span>0{x.i + 1}</span>
          <div>
            {x.symbol} · {x.lots} 手
            <small>
              {x.title} · {px(x.entry)}
            </small>
          </div>
          <ChevronRight />
        </button>
      ))}
    </div>
  );
  const source = p ? "d" + id : "list";
  return (
    <main className={(light ? "light " : "") + (big ? "big " : "") + (old ? "original" : "")}>
      <aside>
        <div className="brand">
          <Activity />
          Market Watch
        </div>
        <h1>计划值守</h1>
        <p>v2.3 设计升级 · 交互预览</p>
        {scenes}
        <div className="spread">
          <small>新版显示</small>
          <div>{controls}</div>
        </div>
        <p className="note">
          12-31 17:34 · UTC+8
          <br />
          模拟账户脱敏快照，仅供预览
        </p>
      </aside>
      <div className="toolbar">
        <button onClick={() => M(true)}>
          <PanelLeft size={17} />
          预览
        </button>
        <div className="switch">
          {["新版", "原图"].map((v, i) => (
            <button key={i} aria-pressed={old === !!i} onClick={() => O(!!i)}>
              {v}
            </button>
          ))}
        </div>
        {old ? <button onClick={() => O(false)}>返回新版</button> : <div>{controls}</div>}
      </div>
      <section className="stage before">
        <div className="label">
          现有界面 <small>开发实例截图</small>
        </div>
        <div className="frame" key={source + tail}>
          <img src={capture[tail && id === 3 ? "b3" : source]} alt="已脱敏的原页面" />
          {id === 3 && (
            <button className="swap" onClick={() => T(!tail)}>
              {tail ? "查看首屏" : "查看下半页"}
            </button>
          )}
        </div>
      </section>
      <section className="stage after">
        <div className="label">
          新版预览 <small>可交互</small>
        </div>
        <div className="frame app" ref={app}>
          {page === "list" ? (
            <List go={go} filter={filter} setFilter={setFilter} />
          ) : (
            <>
              <header className="detail">
                <Icon icon={ArrowLeft} name="返回" onClick={back} />
                <div>
                  {page === "plan" ? <Pair p={p} /> : <strong>{title[page]}</strong>}
                  <small>MT4 模拟 · USD {p && "· " + p.title + " · v" + p.v}</small>
                </div>
                {page === "plan" && <Icon icon={Ellipsis} name="计划管理" onClick={() => go("manage")} />}
              </header>
              <div className="scroll body" key={page + id}>
                {page === "plan" ? <Detail p={p} go={go} /> : <Sub p={p} page={page} go={go} />}
              </div>
              {page === "plan" && (
                <footer className="actions">
                  <button onClick={() => go("tickets")}>
                    {p.wait ? "查看挂单" : "查看持仓"} · {p.size}
                  </button>
                  <button onClick={() => go(p.wait ? "chart" : "rules")}>
                    {p.wait ? "查看趋势线" : "调整计划"}
                  </button>
                </footer>
              )}
            </>
          )}
        </div>
      </section>
      <dialog
        ref={ref}
        onCancel={() => M(false)}
        onClick={(e) => {
          if (e.target === ref.current) M(false);
        }}
      >
        <div className="menu">
          <div className="spread">
            <b>计划值守 · 交互预览</b>
            <Icon icon={X} name="关闭" onClick={() => M(false)} />
          </div>
          <p>
            v2.3 · 12-31 17:34 UTC+8 · 模拟快照
            <br />
            仅供预览，不连接交易账户。
          </p>
          {scenes}
        </div>
      </dialog>
    </main>
  );
}
createRoot(document.getElementById("root")).render(<App />);
