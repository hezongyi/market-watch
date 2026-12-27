import { useRef, useLayoutEffect, useState, useEffect } from "react";
import { createRoot } from "react-dom/client";
import {
  ArrowLeft,
  ArrowUpRight,
  ArrowDownRight,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  Check,
  Plus,
  Minus,
  Sun,
  Moon,
  LogIn,
  Waypoints,
  TrendingDown,
  Crosshair,
  ShieldCheck,
  PenLine,
  RefreshCcw,
  SlidersHorizontal,
  LocateFixed,
  Maximize,
  Hand,
  ChartCandlestick,
  Info,
  X,
  RotateCcw,
  ArrowRight,
  Trash2,
} from "lucide-react";
import { candles } from "./sample";
import { entryGestures } from "../../../web/src/mobile/trading/entryChartGesture";
const L = window.LightweightCharts,
  q = new URLSearchParams(location.search),
  scene = q.get("scene");
const fmt = (x) => (Number.isFinite(x) ? (x / 100000).toFixed(5) : "—");
const date = (t) =>
  new Date((t + 28800) * 1000).toISOString().slice(5, 16).replace("-", "/").replace("T", " ");
const frames = ["H1", "H4", "D1"],
  fields = ["open", "high", "low", "close"],
  names = ["开", "高", "低", "收"];
const blank = () => ({ on: true, n: "14", m: "0.3" });
function buffer(data, opt) {
  if (!opt.on) return 0;
  const n = Number(opt.n);
  if (
    !/^\d+$/.test(opt.n) ||
    n < 2 ||
    n > 200 ||
    !/^\d+(\.\d+)?$/.test(opt.m) ||
    !(+opt.m > 0) ||
    data.length <= n
  )
    return NaN;
  const tr = data
    .slice(1)
    .map((b, i) => Math.max(b.high, data[i].close) - Math.min(b.low, data[i].close));
  const avg = tr
    .slice(n)
    .reduce((a, b) => (a * (n - 1) + b) / n, tr.slice(0, n).reduce((a, b) => a + b, 0) / n);
  return Math.ceil(avg * opt.m - 1e-9);
}
const calc = (a, b, i) => (a && b && a.i < b.i ? a.p + ((b.p - a.p) * (i - a.i)) / (b.i - a.i) : NaN);
function Icon({ label, children, ...props }) {
  return (
    <button aria-label={label} title={label} {...props}>
      {children}
    </button>
  );
}
function Chart({ data, dark, points = [], item, active, move, mini = false, levels = [], apiRef }) {
  const host = useRef(),
    overlay = useRef(),
    latest = useRef(),
    refresh = useRef();
  latest.current = { points, item, active, move, levels };
  useLayoutEffect(() => {
    const el = host.current,
      bg = dark ? "#101419" : "#ffffff",
      accent = dark ? "#90b5ff" : "#2d65db";
    const chart = L.createChart(el, {
      autoSize: true,
      layout: {
        attributionLogo: false,
        background: { color: bg },
        textColor: dark ? "#a9b6cc" : "#647083",
        fontSize: mini ? 10 : 11,
      },
      handleScroll: false,
      handleScale: false,
      crosshair: { mode: L.CrosshairMode.Hidden },
      grid: { vertLines: { visible: false }, horzLines: { color: dark ? "#242c36" : "#edf0f4" } },
      rightPriceScale: { borderVisible: false, scaleMargins: { top: 0.15, bottom: 0.15 } },
      timeScale: {
        lockVisibleTimeRangeOnResize: true,
        visible: !mini,
        timeVisible: true,
        secondsVisible: false,
        borderVisible: false,
        tickMarkFormatter: (t) => date(t).slice(0, 5),
      },
    });
    const series = chart.addSeries(L.CandlestickSeries, {
      upColor: "#16a095",
      downColor: "#e55460",
      wickUpColor: "#16a095",
      wickDownColor: "#e55460",
      borderVisible: false,
      lastValueVisible: false,
      priceLineVisible: false,
      priceFormat: { type: "price", precision: 5, minMove: 0.00001 },
    });
    const bars = data.map((b, i) => ({ ...b, start: b.time * 1000, i }));
    series.setData(
      data.map((b) => ({ time: b.time, ...Object.fromEntries(fields.map((k) => [k, b[k] / 1e5])) })),
    );
    const ts = chart.timeScale(),
      ps = chart.priceScale("right");
    function latestRange() {
      ts.setVisibleLogicalRange({ from: data.length - (mini ? 43 : 34), to: data.length + 1 });
    }
    latestRange();
    const x = (i) => ts.logicalToCoordinate(i),
      y = (p) => series.priceToCoordinate(p / 1e5);
    function render() {
      const { item, points, active } = latest.current,
        w = ts.width() || el.clientWidth - ps.width(),
        h = chart.panes()[0].getHeight();
      if (!w || !h || !overlay.current) return;
      let html = "",
        line = (a, b, c, d, color, dash = "", width = 1) =>
          '<line x1="' +
          a +
          '" y1="' +
          b +
          '" x2="' +
          c +
          '" y2="' +
          d +
          '" stroke="' +
          color +
          '" stroke-width="' +
          width +
          '" stroke-dasharray="' +
          dash +
          '"/>';
      for (const [p, color] of latest.current.levels)
        if (Number.isFinite(p)) html += line(0, y(p), w, y(p), color, "4 3");
      if (active && item) {
        html +=
          line(x(item.i), 0, x(item.i), h, accent, "3 3") +
          line(0, y(item.p), w, y(item.p), accent, "3 3");
      }
      const [a, b] = points;
      if (a && b && b.i > a.i) {
        const to = data.length - 1;
        html += line(x(a.i), y(a.p), x(to), y(calc(a, b, to)), accent, active ? "5 4" : "", 2);
      }
      points.forEach((p, j) => {
        if (!p) return;
        const cx = x(p.i),
          cy = y(p.p),
          draft = active && item === p;
        html +=
          '<circle cx="' +
          cx +
          '" cy="' +
          cy +
          '" r="' +
          (mini ? 3.5 : 5.5) +
          '" fill="' +
          (draft ? bg : accent) +
          '" stroke="' +
          (draft ? accent : bg) +
          '" stroke-width="2"/>';
        if (!mini)
          html +=
            '<g transform="translate(' +
            cx +
            "," +
            (cy < 34 ? cy + 20 : cy - 20) +
            ')"><rect x="-10" y="-10" width="20" height="20" rx="7" fill="' +
            accent +
            '"/><text text-anchor="middle" y="4" fill="' +
            bg +
            '" font-size="12" font-weight="700">' +
            (j ? "B" : "A") +
            "</text></g>";
      });
      let price = "";
      if (item && active && y(item.p) > 0 && y(item.p) < h)
        price =
          '<g transform="translate(' +
          w +
          "," +
          Math.max(11, Math.min(h - 11, y(item.p))) +
          ')"><rect x="0" y="-10" height="20" width="80" fill="' +
          accent +
          '"/><text x="5" y="4" font-size="11" font-weight="600" fill="' +
          bg +
          '">' +
          fmt(item.p) +
          "</text></g>";
      overlay.current.innerHTML =
        '<svg width="' + w + '" height="' + h + '" overflow="hidden">' + html + "</svg>" + price;
    }
    const reset = () => {
      ps.setAutoScale(true);
      requestAnimationFrame(render);
    };
    const gestures =
      !mini &&
      entryGestures(
        el,
        chart,
        series,
        () => ({
          bars,
          cursor:
            latest.current.active && latest.current.item
              ? { bar: bars[latest.current.item.i], price: latest.current.item.p / 1e5 }
              : undefined,
          select: (c) => {
            if (c) latest.current.move(c.bar.i);
          },
        }),
        reset,
        render,
        () => {},
      );
    if (apiRef)
      apiRef.current = {
        latestRange,
        reset,
        focus(i) {
          let range = ts.getVisibleLogicalRange();
          if (range && (i < range.from + 1 || i > range.to - 1)) {
            const half = (range.to - range.from) / 2;
            ts.setVisibleLogicalRange({ from: i - half, to: i + half });
          }
        },
      };
    let init = requestAnimationFrame(() => {
      latestRange();
      requestAnimationFrame(() => {
        if (!el.isConnected || !overlay.current) return;
        const a = latest.current;
        if (a.active && a.item) apiRef?.current?.focus(a.item.i);
        render();
      });
    });
    let raf;
    const ready = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(render);
    };
    ts.subscribeVisibleLogicalRangeChange(ready);
    const ro = new ResizeObserver(ready);
    ro.observe(el);
    refresh.current = ready;
    ready();
    return () => {
      cancelAnimationFrame(init);
      ro.disconnect();
      if (gestures) gestures.dispose();
      cancelAnimationFrame(raf);
      chart.remove();
    };
  }, [data, dark, mini]);
  useLayoutEffect(() => {
    refresh.current?.();
  });
  return (
    <div className="host" ref={host}>
      <svg className="overlay" ref={overlay} />
    </div>
  );
}
function Step({ delta, step, disabled }) {
  const interval = useRef(),
    did = useRef(false),
    fn = useRef(step);
  fn.current = step;
  const stop = () => clearInterval(interval.current);
  useEffect(() => stop, []);
  return (
    <Icon
      label={delta < 0 ? "上一根" : "下一根"}
      disabled={disabled}
      onPointerDown={(e) => {
        stop();
        did.current = false;
        e.currentTarget.setPointerCapture(e.pointerId);
        interval.current = setInterval(() => {
          did.current = true;
          fn.current(delta);
        }, 210);
      }}
      onPointerUp={stop}
      onPointerCancel={stop}
      onLostPointerCapture={stop}
      onClick={(e) => {
        if (!did.current || !e.detail) step(delta);
      }}
    >
      {delta < 0 ? <ChevronLeft /> : <ChevronRight />}
    </Icon>
  );
}
function Editor({ dark, buy, frame, points, apply, back, above }) {
  const [tf, setTf] = useState(frame),
    [drafts, setDrafts] = useState({ [frame]: { points } }),
    api = useRef(),
    [ask, setAsk] = useState("");
  const data = candles(tf),
    last = data.length - 1,
    state = drafts[tf] || { points: [] },
    pair = state.points;
  const idx = state.idx ?? (pair.length === 2 ? 2 : pair.length),
    label = idx ? "终点 B" : "起点 A",
    done = idx === 2;
  const i = state.i ?? (done ? pair[1].i : last - (idx ? 10 : 27)),
    bar = data[i],
    k = state.k ?? (above ? 1 : 2);
  const price = k === 4 ? state.price || "" : fmt(bar[fields[k]]);
  const p = /^\d+(\.\d{1,5})?$/.test(price) ? Math.round(+price * 1e5) : NaN;
  const current = { i, p, k },
    temp = [...pair],
    err = done
      ? ""
      : !(p > 0 && p < 1e9)
        ? "请输入有效价格，最多 5 位小数"
        : idx === 0 && i >= (pair[1]?.i ?? last)
          ? "起点须早于终点"
          : idx === 1 && i <= pair[0].i
            ? "终点须晚于起点"
            : "";
  if (!done) temp[idx] = err && !(p > 0) ? undefined : current;
  const line = calc(temp[0], temp[1], last);
  function patch(v) {
    setDrafts((old) => ({ ...old, [tf]: { ...old[tf], points: pair, ...v } }));
  }
  function move(j) {
    if (!done) {
      patch({ i: j, pan: false });
      api.current?.focus(j);
    }
  }
  function step(delta) {
    setDrafts((old) => {
      const prev = old[tf];
      const n = Math.max(0, Math.min(last, (prev?.i ?? i) + delta));
      return { ...old, [tf]: { ...prev, points: pair, i: n, pan: false } };
    });
  }
  useEffect(() => {
    if (!state.pan && !done) api.current?.focus(i);
  }, [i, tf, done, state.pan]);
  function select(j) {
    const a = pair[j];
    patch({ idx: j, i: a?.i ?? i, k: a?.k ?? k, price: a ? fmt(a.p) : price, pan: false });
  }
  function confirm() {
    if (done) {
      apply(tf, pair);
      return;
    }
    if (err) return;
    if (!idx && !pair[1])
      patch({
        points: temp,
        idx: 1,
        i: Math.max(i + 1, last - 9),
        pan: false,
        k: k === 4 ? (above ? 1 : 2) : k,
      });
    else patch({ points: temp, idx: 2, pan: false });
  }
  const dirty = Object.values(drafts).some((d) => d.i != null) || tf !== frame;
  function leave() {
    if (dirty) setAsk("back");
    else back();
  }
  return (
    <div className="editor">
      <header>
        <Icon label="返回" onClick={leave}>
          <ArrowLeft />
        </Icon>
        <strong>设置趋势线</strong>
        <span>EURUSD</span>
        <em className={buy ? "buy" : "sell"}>{buy ? "多" : "空"}</em>
        <button className="end" onClick={() => setAsk("reset")}>
          <RotateCcw />
          重置
        </button>
      </header>
      <div className="frames">
        {frames.map((f) => (
          <button key={f} aria-pressed={tf === f} onClick={() => setTf(f)}>
            {f}
          </button>
        ))}
        <span className="end" />
        <Icon label="自适应价格轴" onClick={() => api.current.reset()}>
          <Maximize />
        </Icon>
        <Icon
          label={state.pan ? "恢复十字线" : "平移图表"}
          aria-pressed={!!state.pan}
          disabled={done}
          onClick={() => patch({ pan: !state.pan })}
        >
          {state.pan ? <Crosshair /> : <Hand />}
        </Icon>
      </div>
      <div className="subline">
        <span>{date(bar.time)} · UTC+8</span>
        <span>{done ? "已确认两点" : state.pan ? "平移中 · 点十字线恢复" : "选择" + label}</span>
      </div>
      <div className="graph">
        <Chart
          {...{
            data,
            dark,
            points: temp,
            apiRef: api,
            active: !done && !state.pan,
            item: !err || p > 0 ? current : null,
            move,
          }}
        />
      </div>
      <section className="dock">
        <div className="anchors">
          {[0, 1].map((j) => (
            <button
              key={j}
              disabled={j === 1 && !pair[0]}
              aria-pressed={idx === j}
              onClick={() => select(j)}
            >
              <b>{j ? "B" : "A"}</b>
              <span>
                {j ? "终点" : "起点"}
                <strong>{temp[j] ? fmt(temp[j].p) : "待选"}</strong>
              </span>
              <small>{temp[j] ? date(data[temp[j].i].time) : "确认起点后选择"}</small>
            </button>
          ))}
        </div>
        {done ? (
          <div className="review">
            <div>
              最新收盘线值<strong>{fmt(line)}</strong>
            </div>
            <div>
              入场条件
              <strong>
                {tf} 收盘{above ? "上穿" : "下穿"}后{buy ? "买入" : "卖出"}
              </strong>
            </div>
          </div>
        ) : (
          <>
            <div className="steps">
              <Step delta={-1} step={step} disabled={!i} />
              <span>{date(bar.time)}</span>
              <Step delta={1} step={step} disabled={i === last} />
              <button
                onClick={() => {
                  api.current.latestRange();
                  move(last);
                }}
              >
                最新
              </button>
            </div>
            <div className="ohlc">
              {fields.map((f, j) => (
                <button key={f} aria-pressed={k === j} onClick={() => patch({ k: j, pan: false })}>
                  {names[j]}
                  <strong>{fmt(bar[f])}</strong>
                </button>
              ))}
              <Icon
                label="手填价格"
                aria-pressed={k === 4}
                onClick={() => patch({ k: 4, price, pan: false })}
              >
                <PenLine />
              </Icon>
            </div>
            {k === 4 && (
              <input
                autoFocus
                aria-label="锚点价格"
                value={price}
                inputMode="decimal"
                onChange={(e) => patch({ price: e.target.value })}
              />
            )}
          </>
        )}
        <div className={"hint " + (err || line <= 0 ? "error" : "")}>
          {err ||
            (line <= 0
              ? "线值无效，请调整锚点"
              : done
                ? "点击 A 或 B 可重新选点"
                : idx === 0
                  ? "点图定位，左右逐根微调"
                  : "虚线预览 · 最新收盘线值 " + fmt(line))}
        </div>
        <button id="primary" className="primary" disabled={!!err || line <= 0} onClick={confirm}>
          {done ? "使用这条趋势线" : (pair[idx] ? "更新" : "确认") + label}
          {done ? <Check /> : <ArrowRight />}
        </button>
      </section>
      {ask && (
        <Sheet
          title={ask === "reset" ? "重置当前周期的锚点？" : "放弃本次选点？"}
          close={() => setAsk("")}
        >
          <p>已应用到入场规则的趋势线不会改变。</p>
          <button
            className="primary"
            onClick={() => {
              if (ask === "back") return back();
              patch({ points: [], idx: 0, i: last - 27, k: above ? 1 : 2, pan: false });
              api.current.latestRange();
              api.current.reset();
              setAsk("");
            }}
          >
            {ask === "reset" ? "重新选点" : "放弃并返回"}
          </button>
        </Sheet>
      )}
    </div>
  );
}
function Sheet({ title, close, children }) {
  return (
    <div className="shade" onClick={close}>
      <section role="dialog" aria-label={title} onClick={(e) => e.stopPropagation()}>
        <header>
          <strong>{title}</strong>
          <Icon label="关闭" onClick={close} className="end">
            <X />
          </Icon>
        </header>
        {children}
      </section>
    </div>
  );
}
function Select({ label, value, values, change }) {
  return (
    <label>
      {label}
      <span className="select">
        <select aria-label={label} value={value} onChange={(e) => change(e.target.value)}>
          {values.map((v) => (
            <option key={v}>{v}</option>
          ))}
        </select>
        <ChevronDown />
      </span>
    </label>
  );
}
function Seg({ labels, value, change }) {
  return (
    <div className="seg">
      {labels.map((l, i) => (
        <button key={l} aria-pressed={i === value} onClick={() => change(i)}>
          {l}
        </button>
      ))}
    </div>
  );
}
function Atr({ value: v, set, label = "ATR 偏移" }) {
  const [menu, show] = useState("");
  return (
    <div className="atr">
      <button
        className="toggle"
        role="switch"
        aria-checked={v.on}
        onClick={() => {
          set({ ...v, on: !v.on });
          show("");
        }}
      >
        <SlidersHorizontal />
        {label}
        <b className="end" />
      </button>
      {v.on && (
        <>
          <div className="pair">
            {["n", "m"].map((k) => (
              <label key={k}>
                {k === "n" ? "ATR 周期" : "ATR 倍数"}
                <span className="select">
                  <input
                    aria-label={label + (k === "n" ? "周期" : "倍数")}
                    inputMode={k === "n" ? "numeric" : "decimal"}
                    value={v[k]}
                    onChange={(e) => set({ ...v, [k]: e.target.value })}
                  />
                  <Icon
                    label={k === "n" ? "常用周期" : "常用倍数"}
                    onClick={() => show(menu === k ? "" : k)}
                  >
                    <ChevronDown />
                  </Icon>
                </span>
              </label>
            ))}
          </div>
          {menu && (
            <div className="choices">
              {(menu === "n" ? ["7", "14", "20", "50"] : ["0.1", "0.3", "0.5", "1"]).map((x) => (
                <button
                  key={x}
                  aria-pressed={v[menu] === x}
                  onClick={() => {
                    set({ ...v, [menu]: x });
                    show("");
                  }}
                >
                  {x}
                </button>
              ))}
            </div>
          )}
        </>
      )}
    </div>
  );
}
function App() {
  const [dark, theme] = useState(q.has("dark") || matchMedia("(prefers-color-scheme: dark)").matches);
  const [buy, side] = useState(false),
    [mode, choose] = useState(["trend", "editor"].includes(scene) ? 2 : 1),
    [open, go] = useState(scene === "editor" ? "editor" : scene === "guard" ? "guard" : ""),
    [tf, frame] = useState("H4"),
    [above, direction] = useState(false),
    [close, trigger] = useState(0);
  const [offsets, setOffsets] = useState([blank(), blank()]),
    atr = offsets[mode] || offsets[1],
    offset = (v) => setOffsets(offsets.map((opt, i) => (i === mode ? v : opt)));
  const [stop, sl] = useState(blank),
    [guard, protect] = useState(null),
    [draft, edit] = useState(null),
    [lines, setLines] = useState({}),
    [target, setTarget] = useState("1.06800");
  const [summary, review] = useState(false);
  const lineKey = (buy ? "buy" : "sell") + tf;
  const data = candles(tf),
    bar = data.at(-1),
    pair = lines[lineKey] || [],
    line = calc(pair[0], pair[1], data.length - 1),
    ref = mode === 0 ? Math.round(+target * 1e5) : buy ? bar.high : bar.low,
    dist = buffer(data, atr);
  const entry = mode === 2 ? line : ref + (buy ? 1 : -1) * dist,
    stopPrice = (buy ? bar.low : bar.high) + (buy ? -1 : 1) * buffer(data, stop);
  const signal =
    tf +
    (mode === 2
      ? " 收盘" + (above ? "上穿" : "下穿") + "趋势线"
      : close
        ? " 收盘" + (buy ? "高于" : "低于") + "门槛"
        : mode
          ? " 滚动挂单"
          : " 突破挂单");
  const invalid =
    mode === 2 && !pair.length
      ? "请选择两个趋势线锚点"
      : !(entry > 0 && stopPrice > 0 && entry < 1e9 && stopPrice < 1e9)
        ? "请核对价格及 ATR 参数"
        : (entry - stopPrice) * (buy ? 1 : -1) <= 0
          ? "初始止损方向不符"
          : "";
  const guardText = (g) =>
    g.tf +
    " · " +
    (g.n === 1 ? "成交柱收盘" : "第 " + g.n + " 次收盘") +
    " · " +
    (g.on ? g.m + " × ATR(" + g.np + ")" : "无缓冲");
  function showGuard() {
    edit(guard || { tf, n: 1, on: true, np: "14", m: "0.3" });
    go("guard");
  }
  useEffect(() => {
    if (open === "guard" && !draft) showGuard();
  }, []);
  function route(m) {
    go("");
    review(false);
    choose(m);
    document.querySelector(".scroll")?.scrollTo(0, 0);
  }
  function changeSide(v) {
    if (buy === v) return;
    side(v);
    direction(v);
    setTarget(v ? "1.07050" : "1.06800");
  }
  const nav = ["指定价格", "回撤捕捉", "趋势线"];
  return (
    <main data-dark={dark}>
      <aside>
        <div className="brand">
          <ChartCandlestick /> MARKET WATCH
        </div>
        <h1>新建计划</h1>
        <p>入场与保护规则 · 交互预览</p>
        {["回撤捕捉", "成交柱保护", "趋势线选点"].map((s, j) => (
          <button
            key={s}
            aria-pressed={j === (open === "guard" ? 1 : open === "editor" || mode === 2 ? 2 : 0)}
            onClick={() => {
              if (
                (open === "editor" || open === "guard" || open === "stop") &&
                !window.confirm("离开编辑并放弃未应用的修改？")
              )
                return;
              if (j === 1) showGuard();
              else {
                route(j ? 2 : 1);
                if (j) go("editor");
              }
            }}
          >
            <span>0{j + 1}</span>
            {s}
            <ChevronRight className="end" />
          </button>
        ))}
        <p className="explain">
          {open === "editor"
            ? "点选 K 线，微调并确认起点 A 和终点 B。拖动十字线预览斜率，右侧价格轴可以缩放。"
            : open === "guard"
              ? "调整保护周期和 ATR 缓冲。保护只在指定收盘检查一次，不放宽已有止损。"
              : "调节入场偏移，核对预计触发价和初始止损。切换规则试用趋势线选点。"}
        </p>
        <small>合成行情 · 仅本页试算 · 不连接交易账户</small>
      </aside>
      <article>
        {open === "editor" ? (
          <Editor
            {...{
              dark,
              buy,
              frame: tf,
              points: pair,
              above,
              back: () => go(""),
              apply: (f, pts) => {
                setLines({ ...lines, [(buy ? "buy" : "sell") + f]: pts });
                frame(f);
                choose(2);
                go("");
              },
            }}
          />
        ) : (
          <>
            <header>
              <ChartCandlestick className="logo" />
              <strong>新建计划</strong>
              <em>交互预览</em>
              <Icon label="切换主题" className="end" onClick={() => theme(!dark)}>
                {dark ? <Sun /> : <Moon />}
              </Icon>
              <Icon label="预览说明" onClick={() => go("help")}>
                <Info />
              </Icon>
            </header>
            <div className="scroll">
              <div className="market">
                <b>EURUSD</b>
                <small>模拟</small>
                <div className="seg end">
                  <button className="buy" aria-pressed={buy} onClick={() => changeSide(true)}>
                    <ArrowUpRight />
                    做多
                  </button>
                  <button className="sell" aria-pressed={!buy} onClick={() => changeSide(false)}>
                    <ArrowDownRight />
                    做空
                  </button>
                </div>
              </div>
              <section className="card">
                <div className="title">
                  <LogIn />
                  入场
                  <em className="end">
                    {mode === 2 || close ? "收盘后市价" : mode ? "滚动挂单" : "突破挂单"}
                  </em>
                </div>
                <div className="modes">
                  {[Crosshair, TrendingDown, Waypoints].map((I, j) => (
                    <button key={j} aria-pressed={mode === j} onClick={() => choose(j)}>
                      <I />
                      {nav[j]}
                    </button>
                  ))}
                </div>
                {mode === 2 ? (
                  <div className="pair">
                    <Select label="参考周期" values={frames} value={tf} change={frame} />
                    <Select
                      label="收盘条件"
                      values={["上穿", "下穿"]}
                      value={above ? "上穿" : "下穿"}
                      change={(v) => direction(v === "上穿")}
                    />
                  </div>
                ) : (
                  <>
                    <Seg labels={["盘中触发", "收盘确认"]} value={close} change={trigger} />
                    <div className="row">
                      <span>参考周期</span>
                      <div className="choices">
                        {frames.map((f) => (
                          <button key={f} aria-pressed={tf === f} onClick={() => frame(f)}>
                            {f}
                          </button>
                        ))}
                      </div>
                    </div>
                  </>
                )}
                <div className="mini">
                  <div>
                    <ChartCandlestick /> {tf} · 示例行情{" "}
                    {(mode !== 2 || !pair.length) && (
                      <strong className="end">收 {fmt(bar.close)}</strong>
                    )}
                  </div>
                  <div className="plot">
                    <Chart
                      mini
                      data={data}
                      dark={dark}
                      levels={
                        mode === 2
                          ? []
                          : [
                              [entry, "#5088ee"],
                              [stopPrice, "#e55460"],
                            ]
                      }
                      points={mode === 2 ? pair : []}
                    />
                  </div>
                  {mode === 2 && (
                    <button
                      className={pair.length ? "linebtn saved" : "linebtn"}
                      onClick={() => go("editor")}
                    >
                      <span>
                        <Waypoints />
                        {pair.length ? "编辑" : "设置趋势线"}
                        <Maximize />
                      </span>
                    </button>
                  )}
                </div>
                {mode !== 2 ? (
                  <>
                    {mode === 0 ? (
                      <label>
                        基准价
                        <input
                          inputMode="decimal"
                          value={target}
                          onChange={(e) => setTarget(e.target.value)}
                        />
                      </label>
                    ) : (
                      <div className="row">
                        参考柱{buy ? "高点" : "低点"}
                        <strong>{fmt(ref)}</strong>
                      </div>
                    )}
                    <Atr value={atr} set={offset} />
                  </>
                ) : null}
                <div className="quote">
                  <span>
                    {mode === 2 ? "最新收盘线值" : close ? "确认门槛" : "预计挂单价"}
                    <strong>{fmt(entry)}</strong>
                  </span>
                  <small>
                    {mode === 2
                      ? signal
                      : atr.on
                        ? Number.isFinite(dist)
                          ? (buy ? "+ " : "− ") + (dist / 10).toFixed(1) + " pip"
                          : "周期 2–200，倍数须为正"
                        : "无偏移"}
                  </small>
                </div>
                <button className="row stop" onClick={() => go("stop")}>
                  <span>
                    初始止损
                    <small>
                      K 线 · 上一根{buy ? "低点" : "高点"}
                      {stop.on ? " · " + stop.m + " × ATR(" + stop.n + ")" : ""}
                    </small>
                  </span>
                  <strong>{fmt(stopPrice)}</strong>
                  <ChevronRight />
                </button>
              </section>
              <button className="title guard" onClick={showGuard}>
                <ShieldCheck />
                <span>
                  保护规则<small>{guard ? guardText(guard) : "添加成交柱保护"}</small>
                </span>
                {guard ? <PenLine className="end" /> : <Plus className="end" />}
              </button>
              <p className="hint">示例数据仅供交互预览，不会提交交易。</p>
            </div>
            <footer>
              <button onClick={showGuard}>
                <ShieldCheck />
                {guard ? "查看保护" : "添加保护"}
              </button>
              <button className="primary" onClick={() => review(true)}>
                预览规则
                <ArrowRight />
              </button>
            </footer>
            {open === "guard" && draft && (
              <Sheet title="保护规则" close={() => go("")}>
                <div className="preset">
                  <ShieldCheck />
                  <span>
                    {draft.n === 1 ? "成交柱保护" : "K 线一次保护"}
                    <small>按实际成交时间定位，只收紧一次</small>
                  </span>
                  <Check className="end" />
                </div>
                <div className="pair">
                  <Select
                    label="保护周期"
                    values={frames}
                    value={draft.tf}
                    change={(tf) => edit({ ...draft, tf })}
                  />
                  <Select
                    label="成交后第几次收盘"
                    values={["1", "2", "3", "4", "5"]}
                    value={draft.n}
                    change={(v) => edit({ ...draft, n: +v })}
                  />
                </div>
                <Atr
                  label="ATR 缓冲"
                  value={{ ...draft, n: draft.np }}
                  set={(v) => edit({ ...draft, np: v.n, m: v.m, on: v.on })}
                />
                <p>
                  {draft.tf} {draft.n === 1 ? "成交柱收盘" : "第 " + draft.n + " 次收盘"}后，以该柱
                  {buy ? "最低价" : "最高价"}
                  {draft.on ? (buy ? " − " : " + ") + draft.m + " × ATR(" + draft.np + ")" : ""}
                  计算。若不能收紧，保留原止损。
                </p>
                <button
                  className="primary"
                  disabled={!Number.isFinite(buffer(candles(draft.tf), { ...draft, n: draft.np }))}
                  onClick={() => {
                    protect(draft);
                    go("");
                  }}
                >
                  {guard ? "保存修改" : "添加到保护规则"}
                </button>
                {guard && (
                  <button
                    className="remove"
                    onClick={() => {
                      protect(null);
                      go("");
                    }}
                  >
                    <Trash2 />
                    移除保护
                  </button>
                )}
              </Sheet>
            )}
            {open === "stop" && (
              <Stop
                value={stop}
                close={() => go("")}
                apply={(s) => {
                  sl(s);
                  go("");
                }}
              />
            )}
            {open === "help" && (
              <Sheet title="交互预览" close={() => go("")}>
                <p>
                  本页使用合成 EURUSD
                  数据，仅演示入场偏移、保护预设与趋势线编辑。报价、止损与线值为示例，不做交易决策。刷新恢复默认值。
                </p>
                <button className="primary" onClick={() => location.assign(location.pathname)}>
                  <RefreshCcw />
                  重置示例
                </button>
                <details>
                  <summary>第三方声明</summary>
                  <p>
                    TradingView Lightweight Charts™ v5.4.0 · Copyright © 2026 TradingView, Inc.{" "}
                    <a href="https://www.tradingview.com/" target="_blank" rel="noreferrer">
                      TradingView
                    </a>
                  </p>
                  <pre>{LICENSES}</pre>
                </details>
              </Sheet>
            )}
            {summary && (
              <Sheet title="规则预览" close={() => review(false)}>
                <p>
                  EURUSD · {buy ? "做多" : "做空"} · {nav[mode]}
                </p>
                <p>
                  {signal} · {fmt(entry)}
                </p>
                <p>初始止损 · {fmt(stopPrice)}</p>
                <p>保护 · {guard ? guardText(guard) : "未设置"}</p>
                {invalid && <p className="error">{invalid}</p>}
                <button className="primary" onClick={() => review(false)}>
                  返回编辑
                </button>
              </Sheet>
            )}
          </>
        )}
      </article>
    </main>
  );
}
function Stop({ value, close, apply }) {
  const [v, set] = useState(value);
  return (
    <Sheet title="初始止损" close={close}>
      <p>示例取上一根已收盘 K 线。调整止损缓冲不会改变入场门槛。</p>
      <Atr label="止损偏移" value={v} set={set} />
      <button
        className="primary"
        disabled={!Number.isFinite(buffer(candles("H4"), v))}
        onClick={() => apply(v)}
      >
        应用止损
      </button>
    </Sheet>
  );
}
createRoot(document.getElementById("root")).render(<App />);
