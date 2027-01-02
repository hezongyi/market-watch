// Standalone prototype. All transitions below are storyboard data, never execution evidence.
import { CandleProvider } from "../../src/mobile/candlePalette";
import { createRoot } from "react-dom/client";
import { useState, useEffect } from "react";
import {
  Play,
  Pause,
  SkipForward,
  StepForward,
  ArrowLeft,
  Moon,
  Sun,
  ChartCandlestick,
  History,
  Plus,
} from "lucide-react";
import "../../src/mobile/controls.css";
import "../../src/mobile/mobile.css";
import "../../src/mobile/trading/trading.css";
import "../../src/mobile/trading/trade-chart.css";
import TradingPlanList from "../../src/mobile/trading/TradingPlanList";
import {
  TradingOrderList,
  TradingOrderFacts,
} from "../../src/mobile/trading/TradingOrderList";
import WatchReview from "../../src/mobile/trading/WatchReview";
import { WatchCard } from "../../src/mobile/trading/WatchCard";
import CandleSurface from "../../src/mobile/trading/CandleSurface";
import "./preview.css";

const start = Date.parse("2026-10-06T01:00Z"),
  hour = 3600000;
const date = (i: number) =>
  new Date(start + (i + 8) * hour).toISOString().slice(0, 16).replace("T", " ");
const quotes = [
  1.1018, 1.1013, 1.1014, 1.1007, 1.0998, 1.0993, 1.0989, 1.0995, 1.0982,
  1.0976, 1.0972, 1.0965, 1.096,
];
const closes = Array.from(
  { length: 52 },
  (_, i) =>
    1.1037 -
    i * 0.00005 +
    Math.sin(i * 0.48) * 0.00053 +
    Math.sin(i * 1.87) * 0.00018,
).concat(quotes);
const bars = closes.map((v, i) => {
  const a = closes[i - 1] ?? v;
  return {
    start: start + (i - 53) * hour,
    end: start + (i - 52) * hour,
    open: a.toFixed(5),
    close: v.toFixed(5),
    high: (Math.max(a, v) + 0.00014).toFixed(5),
    low: (Math.min(a, v) - 0.00012).toFixed(5),
    source_confirmed: true,
    complete: true,
    time_closed: true,
  };
});
const marks = [
  { start: bars[23].start, price: "1.10160", field: "price" },
  { start: bars[48].start, price: "1.10040", field: "price" },
];
const events = [0, 4, 8, 12];
const tabs = ["图表", "计划", "订单", "结果"];
const key = "oms-r4-storyboard";
const empty = { i: 0, active: false, line: false, guard: false, tab: 0 };
function Preview() {
  const [dark, toggle] = useState(false);
  const [home, leave] = useState(true);
  const [view, show] = useState("");
  const [s, set] = useState(
    () => JSON.parse(localStorage.getItem(key) || "null") || empty,
  );
  const [playing, play] = useState(false);
  const [err, fail] = useState(false);
  const { i, active, tab, line, guard } = s;
  const filled = i >= 4,
    done = i >= 12,
    be = guard && i >= 8;
  const target = "1.10000",
    sl = be ? target : "1.10200",
    tp = "1.09600";
  const pnl = ((1.1 - quotes[i]) * 3000).toFixed(2);
  const note = done
    ? "止盈退出"
    : be
      ? "已移至保本"
      : filled
        ? "持仓管理"
        : active
          ? "等待成交"
          : "选择趋势线";
  const orders = Array.from({ length: 3 }, (_, n) => ({
    ticket: "P-10" + n,
    symbol: "EURUSD",
    order_type: filled ? "sell" : "sell_stop",
    status: filled ? "position" : "pending",
    lots: "0.01",
    open_price: target,
    sl,
    tp,
    commission: "0",
    swap: "0",
    profit: (+pnl / 3).toFixed(2),
    broker_time: date(4),
  }));
  const snapshot = {
    captured_at: start + i * hour,
    complete: true,
    orders,
    instruments: [
      {
        symbol: "EURUSD",
        tick_value: "1",
        tick_size: "0.00001",
        lot_step: "0.01",
      },
    ],
    quotes: {
      EURUSD: {
        bid: (quotes[i] - 0.00012).toFixed(5),
        ask: quotes[i].toFixed(5),
        observed_at: Date.now(),
      },
    },
  };
  const spec = {
    title: "EURUSD 趋势突破",
    steps: [
      {
        id: "open",
        intent: {
          action: "open",
          symbol: "EURUSD",
          order_type: "sell_stop",
          lots: "0.03",
        },
        condition: { signal: { timeframe: "H1" } },
      },
    ],
  };
  const plan = {
    id: "demo",
    state: "active",
    spec,
    approved_spec: spec,
    version: 1,
    approved_version: 1,
    commands: [],
    timeline: [],
    workflow: {
      group: "watching",
      remaining: filled ? "0.03" : "0",
      watch_reliable: true,
      phase: filled ? "fixed_stop" : "pending",
      positions: filled ? 3 : 0,
      pending: filled ? 0 : 3,
      watch_orders: orders,
      created_at: start,
      watch_verified_at: Date.now(),
      running: true,
      managing: filled,
    },
  };
  const account = {
    id: "story",
    identity: { currency: "USD" },
    watch_v1: true,
    snapshot,
    plans: [plan],
  };
  function update(v) {
    set((prev) => ({ ...prev, ...v }));
  }
  function change(v) {
    show(v);
    play(false);
  }
  function jump(n) {
    update({ i: n });
    play(false);
    show("");
  }
  useEffect(() => {
    if (!home) localStorage.setItem(key, JSON.stringify(s));
  }, [home, s]);
  useEffect(() => {
    if (!playing) return;
    const timer = setInterval(
      () => set((x) => ({ ...x, i: Math.min(x.i + 1, 12) })),
      850,
    );
    return () => clearInterval(timer);
  }, [playing]);
  useEffect(() => {
    if (done) play(false);
  }, [done]);
  function enter(fresh) {
    if (fresh) set(empty);
    leave(false);
    change("");
  }
  const ready = active && !done;
  return (
    <div className="mobile-app" data-theme={dark ? "dark" : "light"}>
      <CandleProvider light={!dark} report={() => {}}>
        <main className="mobile-controls preview">
          <header className="pr-head">
            {!home && (
              <button
                aria-label="返回"
                onClick={() => (view ? change("") : (play(false), leave(true)))}
              >
                <ArrowLeft size={20} />
              </button>
            )}
            <strong>{home ? "历史复盘" : view || "EURUSD · H1"}</strong>
            <small>合成预览</small>
            <button aria-label="切换主题" onClick={() => toggle(!dark)}>
              {dark ? <Sun size={18} /> : <Moon size={18} />}
            </button>
          </header>
          {home ? (
            <section className="pr-home">
              <p>更多 / 交易工具</p>
              <div className="pr-intro">
                <ChartCandlestick size={30} />
                <h2>在过去的行情里练习交易</h2>
                <p>EURUSD · H1　10,000 USD</p>
                <p>2026-10-06 09:00 — 21:00　UTC+8</p>
                <button className="pr-action" onClick={() => enter(true)}>
                  <Plus size={17} />
                  新建复盘
                </button>
              </div>
              {localStorage.getItem(key) && (
                <button className="pr-resume" onClick={() => enter(false)}>
                  <History size={18} />
                  继续复盘 · {date(i)}　›
                </button>
              )}
              <button className="pr-resume" onClick={() => enter(false)}>
                从图表进入 · EURUSD H1　›
              </button>
              <p>
                交互样例使用固定走势和预设操作，不连接账户。画线、审阅与调整只展示操作路径，不执行交易。
              </p>
            </section>
          ) : (
            <>
              <div className="pr-clock">
                <b>{date(i)}</b> UTC+8{" "}
                <span>虚拟账户 · {playing ? "播放中" : "暂停"}</span>
              </div>
              {!view && (
                <nav>
                  {tabs.map((v, k) => (
                    <button
                      key={v}
                      aria-pressed={k === tab}
                      onClick={() => update({ tab: k })}
                    >
                      {v}
                    </button>
                  ))}
                </nav>
              )}
              <div className="pr-body trading-page mobile-trading">
                {view === "审阅计划" ? (
                  <>
                    <WatchReview
                      symbol="EURUSD"
                      side="sell"
                      frame="H1"
                      sl={sl}
                      tp={tp}
                      notice="仅演练"
                      quote={{
                        lots: "0.03",
                        allocation: ["0.01", "0.01", "0.01"],
                        trend: { price: target },
                        fee_usd: "0",
                        worst_risk: "6",
                      }}
                    />
                    <p>固定审阅样例 · 四区编辑器在正式接入时使用</p>
                    <button
                      className="pr-action"
                      onClick={() => {
                        change("");
                        update({ active: true, tab: 1 });
                      }}
                    >
                      模拟启动
                    </button>
                  </>
                ) : view === "计划详情" ? (
                  <>
                    <strong>EURUSD · 做空 H1</strong>
                    <WatchCard
                      plan={plan}
                      account={account}
                      stale={false}
                      detail
                      hero
                    />
                    <button
                      className="pr-action"
                      onClick={() => change("调整保护")}
                    >
                      调整保护
                    </button>
                  </>
                ) : view === "调整保护" ? (
                  <>
                    <h3>到价保本</h3>
                    <p>
                      当 Ask ≤ 1.09800
                      时，逐票移动至各自开仓价。此处只预览固定样例。
                    </p>
                    <button
                      className="pr-action"
                      onClick={() => {
                        update({ guard: true, tab: 0 });
                        change("");
                      }}
                    >
                      模拟确认
                    </button>
                  </>
                ) : view.startsWith("P-") ? (
                  <TradingOrderFacts
                    order={orders.find((o) => o.ticket === view)}
                    currency="USD"
                    snapshot={snapshot}
                    verified
                  />
                ) : tab === 0 ? (
                  <>
                    <div className="pr-plot">
                      {err ? (
                        "图表加载失败"
                      ) : (
                        <CandleSurface
                          bars={bars.slice(0, 53 + i)}
                          levels={
                            active
                              ? [
                                  {
                                    label: "入场",
                                    price: +target,
                                    color: "#4485dc",
                                  },
                                  { label: "SL", price: +sl, color: "#c55353" },
                                  { label: "TP", price: +tp, color: "#09977c" },
                                ]
                              : []
                          }
                          points={line ? marks : []}
                          digits={5}
                          select={() => {}}
                          fail={() => fail(true)}
                        />
                      )}
                    </div>
                    {active ? (
                      <div className="pr-clock">
                        {note}
                        <span>{quotes[i].toFixed(5)}</span>
                      </div>
                    ) : (
                      <button
                        disabled={i > 0}
                        className="pr-action"
                        onClick={() =>
                          line ? change("审阅计划") : update({ line: true })
                        }
                      >
                        {i
                          ? "请新建样例回到起点"
                          : line
                            ? "创建计划"
                            : "绘制示例趋势线"}
                      </button>
                    )}
                  </>
                ) : tab === 1 && ready ? (
                  <TradingPlanList
                    plans={[plan]}
                    account={account}
                    online={false}
                    open={() => change("计划详情")}
                  />
                ) : tab === 2 && ready ? (
                  <TradingOrderList
                    orders={orders}
                    snapshot={snapshot}
                    complete
                    partial={false}
                    outdated={false}
                    onSelect={(o) => change(o.ticket)}
                    onOpenPnl={() => update({ tab: 3 })}
                  />
                ) : !active ? (
                  <p>尚未创建计划，请从起点图表开始。</p>
                ) : (
                  <>
                    <h3>EURUSD · {note}</h3>
                    <p>{done ? "已实现净盈亏" : "当前净浮盈亏"} · USD</p>
                    <strong className="pr-value">
                      {filled ? "+" + pnl : "—"}
                    </strong>
                    <p>{done ? "三笔止盈 · 2.00 R" : "初始风险 6.00 USD"}</p>
                    {events
                      .filter((n) => n <= i)
                      .map((n) => (
                        <div className="pr-clock" key={n}>
                          {date(n).slice(-5)}
                          <span>
                            {n === 0
                              ? "模拟启动"
                              : n === 4
                                ? "三笔成交"
                                : n === 8
                                  ? guard
                                    ? "保本完成"
                                    : "继续持仓"
                                  : "全部平仓"}
                          </span>
                        </div>
                      ))}
                    <p>固定演示 · 未计费用与滑点</p>
                  </>
                )}
              </div>
              {!view && (
                <footer>
                  <progress max={12} value={i} />
                  <div>
                    <button disabled={done} onClick={() => jump(i + 1)}>
                      <StepForward size={16} />
                      下一根
                    </button>
                    <button
                      className="pr-play"
                      disabled={done}
                      aria-label={playing ? "暂停" : "播放"}
                      onClick={() => play(!playing)}
                    >
                      {playing ? <Pause /> : <Play />}
                    </button>
                    <button
                      disabled={done}
                      onClick={() => jump(events.find((n) => n > i) ?? 12)}
                    >
                      <SkipForward size={16} />
                      下一事件
                    </button>
                  </div>
                </footer>
              )}
            </>
          )}
        </main>
      </CandleProvider>
    </div>
  );
}
createRoot(document.getElementById("root")!).render(<Preview />);
