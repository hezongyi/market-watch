"use strict";
const $ = (id) => document.getElementById(id);
const icons = {
  back: "M20 12H4M11 5l-7 7 7 7",
  close: "M6 6l12 12M18 6 6 18",
  left: "M15 6l-6 6 6 6",
  right: "M9 6l6 6-6 6",
  down: "M6 9l6 6 6-6",
  cross: "M12 1v5m0 12v5M1 12h5m12 0h5M12 3a9 9 0 1 1 0 18 9 9 0 1 1 0-18M12 12h.01",
  minus: "M5 12h14",
  plus: "M5 12h14M12 5v14",
  fit: "M3 9V4h5m8 0h5v5M3 15v5h5m8 0h5v-5M8 12h8",
  latest:
    "M12 2v3m0 14v3M2 12h3m14 0h3M12 5a7 7 0 1 1 0 14 7 7 0 1 1 0-14M12 10a2 2 0 1 1 0 4 2 2 0 1 1 0-4",
  sliders:
    "M3 7h10m5 0h3M3 17h3m5 0h10M13 7a2.5 2.5 0 1 1 5 0 2.5 2.5 0 1 1-5 0M6 17a2.5 2.5 0 1 1 5 0 2.5 2.5 0 1 1-5 0",
};
const svg = (name) =>
  '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="' + icons[name] + '"/></svg>';
document.querySelectorAll("[data-icon]").forEach((el) => (el.innerHTML = svg(el.dataset.icon)));
const clamp = (x, a, b) => Math.min(b, Math.max(a, x));
const fmt = (ticks) => (ticks / 1e5).toFixed(5);
const pips = (ticks) => (Math.abs(ticks) / 10).toFixed(1);
const clock = (t) =>
  new Date((t + 8 * 3600) * 1000).toISOString().slice(5, 16).replace("T", " ").replace("-", "/");
const params = new URLSearchParams(location.search);
let dark = params.has("dark") || matchMedia("(prefers-color-scheme: dark)").matches;
let candle = params.get("sl") !== "fixed";
let frame = "H4",
  cursor = null,
  manual = false,
  mode = "auto",
  rows = [],
  pending = 0;
let focusTime = null,
  rawEntry = 106780,
  take = 106260;
const frames = { M15: 1, M30: 2, H1: 4, H4: 16, D1: 96, W1: 480 };
const keys = ["open", "high", "low", "close"];
const keyLabel = ["开", "高", "低", "收"];
const tags = ["入场", "止损", "止盈"];
const inks = ["accent", "down", "up"];
// One deterministic M15 tape, 60 complete weeks. Prices are integer EURUSD ticks.
function sample() {
  let seed = 19;
  const random = () => (seed = (Math.imul(1664525, seed) + 1013904223) >>> 0) / 4294967296;
  const data = [];
  const tail = [
    107012, 107085, 107142, 107109, 107225, 107263, 107190, 107098, 107152, 107206, 107119, 107044,
    107003, 106925, 106861, 106901, 106998, 106949, 106919, 106846, 106776, 106812, 106898, 106999,
    107054, 106980, 107016, 106902, 106880, 106991, 107043, 107061, 107016, 106967, 106906, 106946,
    106981, 106892, 106834, 106858, 106791, 106821, 106864, 106834, 106892, 106935, 106884, 106919,
  ];
  const end = Date.UTC(2026, 11, 18, 22) / 1000;
  let p = 107000;
  for (let h = 0; h < 60 * 30; h++) {
    const open = p;
    const k = h - 60 * 30 + tail.length;
    let target =
      k >= 0
        ? tail[k]
        : Math.round(107000 + 700 * Math.sin(h / 48) + 330 * Math.cos(h / 9) + 130 * (random() - 0.5));
    for (let j = 0; j < 16; j++) {
      const t = h * 16 + j,
        v = (j + 1) / 16;
      const close = Math.round(
        open + (target - open) * v + Math.sin(v * Math.PI) * (random() - 0.5) * 50,
      );
      data.push({
        time: end - 60 * 604800 + 172800 + Math.floor(t / 480) * 604800 + (t % 480) * 900,
        open: p,
        close,
        high: Math.max(p, close) + Math.ceil(random() * 17),
        low: Math.min(p, close) - Math.ceil(random() * 18),
      });
      p = close;
    }
  }
  return data;
}
const tape = sample();
const cache = {};
function candles(f) {
  if (cache[f]) return cache[f];
  const span = frames[f],
    result = [];
  for (let i = 0; i < tape.length; i += span) {
    const batch = tape.slice(i, i + span);
    result.push({
      time: batch[0].time,
      open: batch[0].open,
      close: batch.at(-1).close,
      high: Math.max(...batch.map((b) => b.high)),
      low: Math.min(...batch.map((b) => b.low)),
    });
  }
  return (cache[f] = result);
}
const days = candles("D1"),
  root = days.at(-1);
const ranges = days
  .slice(1)
  .map((bar, i) => Math.max(bar.high, days[i].close) - Math.min(bar.low, days[i].close));
const atr = ranges
  .slice(14)
  .reduce((a, r) => (a * 13 + r) / 14, ranges.slice(0, 14).reduce((a, r) => a + r, 0) / 14);
const dynamicStop = root.high + Math.ceil(0.3 * atr);
let fixedStop = 107300;
const stop = () => (candle ? dynamicStop : fixedStop);
const prices = () => [rawEntry, stop(), take];
const chart = LightweightCharts.createChart($("host"), {
  autoSize: true,
  handleScroll: false,
  handleScale: false,
  layout: { attributionLogo: false, fontSize: 11 },
  crosshair: {
    vertLine: { visible: false, labelVisible: false },
    horzLine: { visible: false, labelVisible: false },
  },
  grid: { vertLines: { visible: false } },
  timeScale: { visible: false, lockVisibleTimeRangeOnResize: true },
  rightPriceScale: { borderVisible: false, minimumWidth: 64, scaleMargins: { top: 0.1, bottom: 0.1 } },
});
const series = chart.addSeries(LightweightCharts.CandlestickSeries, {
  borderVisible: false,
  priceLineVisible: false,
  lastValueVisible: false,
  priceFormat: { type: "price", precision: 5, minMove: 0.00001 },
  autoscaleInfoProvider: (base) => {
    const a = base(),
      r = a?.priceRange;
    if (!r) return a;
    const levels = prices()
      .map((t) => t / 1e5)
      .filter(
        (p) =>
          mode === "all" ||
          (p >= r.minValue - (r.maxValue - r.minValue) * 0.5 &&
            p <= r.maxValue + (r.maxValue - r.minValue) * 0.5),
      );
    const lo = Math.min(r.minValue, ...levels),
      hi = Math.max(r.maxValue, ...levels);
    if (mode === "all" || hi - lo < 2 * (r.maxValue - r.minValue))
      a.priceRange = { minValue: lo, maxValue: hi };
    return a;
  },
});
const ts = chart.timeScale(),
  ps = chart.priceScale("right");
const w = () => $("host").clientWidth - ps.width(),
  h = () => chart.panes()[0].getHeight();
const yOf = (t) => series.priceToCoordinate(t / 1e5);
const tickAt = (y) => Math.round(series.coordinateToPrice(y) * 1e5);
function theme() {
  document.documentElement.classList.toggle("dark", dark);
  const css = getComputedStyle(document.documentElement),
    color = (n) => css.getPropertyValue("--" + n).trim();
  chart.applyOptions({
    layout: { background: { color: color("paper") }, textColor: color("muted") },
    grid: { horzLines: { color: color("line") } },
  });
  series.applyOptions({
    upColor: color("up"),
    downColor: color("down"),
    wickUpColor: color("up"),
    wickDownColor: color("down"),
  });
}
let noteTimer;
function note(text) {
  clearTimeout(noteTimer);
  $("note").textContent = text;
  $("note").hidden = false;
  noteTimer = setTimeout(() => ($("note").hidden = true), 1900);
}
function paint() {
  if (pending) return;
  pending = requestAnimationFrame(() => {
    pending = 0;
    if (!w() || !h() || yOf(stop()) == null) return;
    const r = ts.getVisibleLogicalRange();
    const from = Math.max(0, Math.ceil(r.from)),
      to = Math.min(rows.length - 1, Math.floor(r.to));
    const count = frames[frame] === 16 && to - from < 24 ? 3 : 4;
    const showTime = frames[frame] < 16 || (frame === "H4" && count === 3);
    if (to < from) return;
    const indices = Array.from({ length: count }, (_, i) =>
      Math.round(from + (i * (to - from)) / (count - 1)),
    );
    const times = indices.map(i => clock(rows[i].time));
    const text = times.map((s, i) =>
      showTime ? (count === 3 ? s : i === 0 ? s.slice(0, 5) : s.slice(-5)) : s.slice(0, 5),
    );
    const labels = text.map((v) => "<span>" + v + "</span>").join("");
    if ($("times").innerHTML !== labels) $("times").innerHTML = labels;
    const x = cursor && ts.logicalToCoordinate(cursor.i),
      y = cursor && yOf(cursor.price);
    const show = cursor && x >= 0 && x < w() && y >= 0 && y < h();
    $("cursor").hidden = !show;
    if (show) {
      $("x").style.left = $("dot").style.left = x + "px";
      $("y").style.top = $("dot").style.top = y + "px";
      $("py").textContent = fmt(cursor.price);
      $("py").style.top = clamp(y, 13, h() - 13) + "px";
      $("px").textContent = clock(rows[cursor.i].time);
      $("px").style.left = clamp(x - $("px").offsetWidth / 2, 0, w() - $("px").offsetWidth) + "px";
    }
    const labelLeft = $("px").offsetLeft;
    const labelRight = labelLeft + $("px").offsetWidth;
    let end = -4;
    Array.from($("times").children).forEach((label, i) => {
      const width = label.offsetWidth;
      const left = clamp(ts.logicalToCoordinate(indices[i]) - width / 2, 6, w() - width);
      const hide = left < end + 4 || (show && left < labelRight + 4 && left + width > labelLeft - 4);
      label.style.visibility = hide ? "hidden" : "visible";
      label.style.left = left + "px";
      if (!hide) end = left + width;
    });
    const used = show ? [clamp(y, 13, h() - 13)] : [];
    prices().forEach((price, i) => {
      const line = $("marks").children[i],
        pos = yOf(price);
      const off = pos < 0 || pos > h();
      let top = clamp(pos, 13, h() - 13);
      if (off) {
        while (used.some((u) => Math.abs(u - top) < 24)) top += pos < 0 ? 25 : -25;
      }
      line.classList.toggle("off", off);
      line.style.top = (off ? top : pos) + "px";
      line.firstChild.style.top = top - (off ? top : pos) + "px";
      line.firstChild.textContent = (off ? (pos < 0 ? "↑ " : "↓ ") : "") + tags[i] + " " + fmt(price);
      line.firstChild.hidden = used.some((u) => Math.abs(u - top) < 24);
      if (!line.firstChild.hidden) used.push(top);
    });
    $("axis").hidden = !manual;
  });
}
for (const [i, color] of ["#2967d8", "#cb4055", "#008475"].entries()) {
  const line = document.createElement("div");
  line.className = "level";
  line.style.color = color;
  line.style.setProperty("--label", color);
  line.innerHTML = "<span></span>";
  $("marks").append(line);
}
function tools() {
  const locked = !!cursor;
  $("inspect").setAttribute("aria-pressed", String(locked));
  $("picking").hidden = !locked;
  $("summary").hidden = locked;
  for (const [id, icon, title] of locked
    ? [
        ["left", "left", "上一根"],
        ["right", "right", "下一根"],
      ]
    : [
        ["left", "minus", "缩小 K 线"],
        ["right", "plus", "放大 K 线"],
      ]) {
    $(id).innerHTML = svg(icon);
    $(id).setAttribute("aria-label", title);
  }
  $("prices").innerHTML = prices()
    .map(
      (p, i) =>
        '<button data-level="' +
        i +
        '" style="color:var(--' +
        inks[i] +
        ')"><span>' +
        tags[i] +
        (i === 0 ? " · H4" : i === 1 && candle ? " · D1" : "") +
        svg("right") +
        "</span>" +
        fmt(p) +
        "</button>",
    )
    .join("");
  $("risk").textContent = "止损 " + pips(stop() - rawEntry) + " pip";
  $("reward").textContent = "预计盈利 " + ((rawEntry - take) / (stop() - rawEntry)).toFixed(2) + " R";
  $("actions").innerHTML = tags
    .map((t, i) =>
      i === 1 && candle
        ? '<button disabled class="lock">K 线止损</button>'
        : '<button data-field="' + i + '">设为' + t + "</button>",
    )
    .join("");
}
$("ohlc").innerHTML = keys
  .map((key, i) => '<button data-key="' + key + '"><span>' + keyLabel[i] + "</span><b></b></button>")
  .join("");
function readout() {
  const bar = rows[cursor?.i ?? rows.length - 1];
  $("stamp").textContent = clock(bar.time) + "  UTC+8";
  $("swing").textContent = "振幅 " + pips(bar.high - bar.low) + " pip";
  keys.forEach((k, i) => {
    const b = $("ohlc").children[i];
    b.lastChild.textContent = fmt(bar[k]);
    b.setAttribute("aria-pressed", String(cursor?.key === k));
  });
  $("left").disabled = cursor?.i === 0;
  $("right").disabled = cursor?.i === rows.length - 1;
  if (cursor) {
    $("price").textContent =
      (cursor.key ? keyLabel[keys.indexOf(cursor.key)] + " · " : "") + fmt(cursor.price);
    $("distance").textContent =
      "距入场 " + pips(cursor.price - rawEntry) + "  ·  距止损 " + pips(cursor.price - stop()) + " pip";
  }
  paint();
}
function pick(i, price, key) {
  if (i < 0 || i >= rows.length || !(price > 0)) return;
  const first = !cursor;
  cursor = { i, price, key };
  focusTime = rows[i].time;
  if (first) tools();
  readout();
}
function clear() {
  cursor = null;
  focusTime = null;
  tools();
  readout();
}
function horizontal(from, count) {
  count = clamp(count, 6, Math.min(rows.length + 3, 180));
  from = clamp(from, -0.5, rows.length + 3 - count);
  ts.setVisibleLogicalRange({ from, to: from + count });
  paint();
}
function autoscale(all = false) {
  mode = all ? "all" : "auto";
  manual = false;
  ps.setAutoScale(true);
  series.applyOptions({});
  requestAnimationFrame(paint);
}
function latest() {
  $("note").hidden = true;
  clear();
  autoscale();
  horizontal(rows.length - 35, 38);
}
function change(next, ref = false) {
  const range = ts.getVisibleLogicalRange();
  clearTimeout(noteTimer);
  $("note").hidden = true;
  const time = ref
    ? root.time
    : (focusTime ??
      (range && range.to < rows.length - 1
        ? rows[Math.round((range.from + range.to) / 2)]?.time
        : null));
  const prior = cursor?.price;
  frame = next;
  rows = candles(frame);
  clear();
  $("frames").innerHTML =
    ["M15", frame === "M30" ? "M30" : "H1", "H4", "D1", "W1"]
      .map(
        (f) => '<button aria-pressed="' + (frame === f) + '" data-frame="' + f + '">' + f + "</button>",
      )
      .join("") +
    '<button aria-label="全部周期">' +
    svg("down") +
    "</button>";
  series.setData(
    rows.map((b) => ({
      time: b.time,
      open: b.open / 1e5,
      close: b.close / 1e5,
      low: b.low / 1e5,
      high: b.high / 1e5,
    })),
  );
  autoscale();
  const index = time ? rows.findLastIndex((b) => b.time <= time) : rows.length - 1;
  horizontal(time ? index - 19 : rows.length - 35, 38);
  if (ref) {
    pick(index, root.high, "high");
    note("止损参考柱 · 最高价 + 0.3 × ATR14");
  } else if (time && prior) {
    pick(index, prior);
    focusTime = time;
    requestAnimationFrame(() => {
      const y = yOf(prior);
      if (y < 0 || y > h()) {
        const v = ps.getVisibleRange();
        vertical(Math.min(v.from, prior / 1e5), Math.max(v.to, prior / 1e5));
      }
    });
  }
  readout();
}
function move(step) {
  if (!cursor) {
    const r = ts.getVisibleLogicalRange(),
      count = (r.to - r.from) * (step > 0 ? 0.75 : 1.33);
    horizontal(r.to - count, count);
    return;
  }
  const i = cursor.i + step;
  if (!rows[i]) return;
  const r = ts.getVisibleLogicalRange();
  if (i <= r.from || i >= r.to) horizontal(r.from + step, r.to - r.from);
  pick(i, cursor.key ? rows[i][cursor.key] : cursor.price, cursor.key);
}
$("left").onclick = () => move(-1);
$("right").onclick = () => move(1);
$("inspect").onclick = () => {
  if (cursor) return clear();
  const i = clamp(Math.round(ts.coordinateToLogical(w() / 2)), 0, rows.length - 1);
  pick(i, rows[i].close);
};
$("ohlc").onclick = (e) => {
  const k = e.target.closest("button")?.dataset.key;
  if (!k) return;
  const i = cursor?.i ?? rows.length - 1;
  if (ts.logicalToCoordinate(i) > w()) horizontal(i - 35, 38);
  pick(i, rows[i][k], k);
};
$("dec").onclick = () => pick(cursor.i, cursor.price - 1);
$("inc").onclick = () => pick(cursor.i, cursor.price + 1);
$("latest").onclick = latest;
$("fit").onclick = () => {
  autoscale(true);
  note("已显示全部计划价位");
};
$("axis").onclick = () => autoscale();
$("prices").onclick = (e) => {
  const i = Number(e.target.closest("button")?.dataset.level);
  if (i === 1 && candle) return change("D1", true);
  if (i === 0) return change("H4");
  if (i === 2 || i === 1) {
    autoscale(true);
    pick(rows.length - 1, prices()[i]);
    horizontal(rows.length - 35, 38);
  }
};
$("actions").onclick = (e) => {
  const i = Number(e.target.dataset.field);
  if (!cursor || !Number.isInteger(i) || (i === 1 && candle)) return;
  const p = cursor.price;
  if (i === 0 && (p >= stop() || p <= take)) return note("空单入场价需位于止盈和止损之间");
  if (i === 1 && p <= rawEntry) return note("空单止损需高于入场价");
  if (i === 2 && p >= rawEntry) return note("空单止盈需低于入场价");
  if (i === 0) rawEntry = p;
  else if (i === 1) fixedStop = p;
  else take = p;
  clear();
  autoscale();
  note("已更新预览中的" + tags[i] + "价");
};
// One gesture owner. A second finger cancels a pending tap, even after it lifts.
const pad = $("touch"),
  fingers = new Map();
let gesture,
  hold,
  lastAxis = 0;
function tap(p) {
  if (p.x < 0 || p.x >= w() || p.y < 0 || p.y >= h()) return;
  const edge = Array.from($("marks").children).find(
    (el) => el.classList.contains("off") && p.x > w() - 25 && Math.abs(el.offsetTop - p.y) < 14,
  );
  if (edge) {
    autoscale(true);
    return;
  }
  const i = Math.round(ts.coordinateToLogical(p.x));
  if (rows[i]) pick(i, tickAt(p.y));
}
function distance(a, b) {
  return Math.max(10, Math.hypot(a.x - b.x, a.y - b.y));
}
function position(e) {
  const box = pad.getBoundingClientRect();
  return { x: e.clientX - box.left, y: e.clientY - box.top };
}
function vertical(lo, hi) {
  if (lo <= 0 || hi - lo < 0.0001 || hi - lo > 0.5) return;
  manual = true;
  ps.setAutoScale(false);
  ps.setVisibleRange({ from: lo, to: hi });
  paint();
}
pad.onpointerdown = (e) => {
  if (e.button !== 0 || !w()) return;
  clearTimeout(hold);
  pad.setPointerCapture(e.pointerId);
  const p = position(e);
  fingers.set(e.pointerId, p);
  const r = ts.getVisibleLogicalRange();
  if (fingers.size === 2) {
    const [a, b] = fingers.values();
    gesture = {
      type: "pinch",
      d: distance(a, b),
      center: ts.coordinateToLogical((a.x + b.x) / 2),
      count: r.to - r.from,
    };
    return;
  }
  if (fingers.size > 2) return;
  const axis = p.x >= w();
  gesture = {
    type: axis ? "axis" : p.y >= h() ? "pan" : cursor ? "drag" : "pan",
    p,
    r,
    vertical: ps.getVisibleRange(),
    x: cursor ? ts.logicalToCoordinate(cursor.i) : 0,
    y: cursor ? yOf(cursor.price) : 0,
    started: false,
  };
  if (!axis && !cursor && p.y < h())
    hold = setTimeout(() => {
      tap(p);
      if (cursor)
        Object.assign(gesture, {
          type: "drag",
          started: true,
          x: ts.logicalToCoordinate(cursor.i),
          y: yOf(cursor.price),
        });
    }, 340);
};
pad.onpointermove = (e) => {
  if (!fingers.has(e.pointerId) || !gesture) return;
  const p = position(e);
  fingers.set(e.pointerId, p);
  const g = gesture;
  if (g.type === "pinch") {
    if (fingers.size !== 2) return;
    const [a, b] = fingers.values(),
      count = clamp((g.count * g.d) / distance(a, b), 6, Math.min(rows.length + 3, 180));
    horizontal(g.center - ((a.x + b.x) / 2 / w()) * count, count);
    return;
  }
  const dx = p.x - g.p.x,
    dy = p.y - g.p.y;
  if (!g.started && Math.hypot(dx, dy) < 5) return;
  g.started = true;
  clearTimeout(hold);
  const v = g.vertical;
  if (g.type === "axis" && v) {
    const mid = (v.to + v.from) / 2,
      span = ((v.to - v.from) * Math.exp((dy * 2.5) / h())) / 2;
    vertical(mid - span, mid + span);
  } else if (g.type === "drag") {
    const i = clamp(Math.round(ts.coordinateToLogical(clamp(g.x + dx, 0, w() - 1))), 0, rows.length - 1);
    pick(i, tickAt(clamp(g.y + dy, 0, h() - 1)));
  } else if (g.type === "pan") {
    const span = g.r.to - g.r.from;
    horizontal(g.r.from - (dx / w()) * span, span);
    if (manual && v) {
      const shift = ((dy * 0.8) / h()) * (v.to - v.from);
      vertical(v.from + shift, v.to + shift);
    }
  }
};
function release(e) {
  clearTimeout(hold);
  if (!fingers.delete(e.pointerId)) return;
  const g = gesture;
  if (!fingers.size) gesture = null;
  if (!g || g.started || g.type === "pinch" || e.type !== "pointerup") return;
  const p = position(e);
  if (g.type === "axis") {
    if (
      [...$("marks").children].some(
        (el) => el.classList.contains("off") && Math.abs(el.offsetTop - p.y) < 14,
      )
    ) {
      autoscale(true);
      return;
    }
    if (performance.now() - lastAxis < 320 && lastAxis) {
      autoscale();
      lastAxis = 0;
    } else lastAxis = performance.now();
  } else tap(p);
}
pad.onpointerup = pad.onpointercancel = pad.onlostpointercapture = release;
pad.addEventListener("touchstart", (e) => e.preventDefault(), { passive: false });
pad.oncontextmenu = (e) => e.preventDefault();
pad.onwheel = (e) => {
  e.preventDefault();
  const p = position(e),
    scale = Math.exp(Math.sign(e.deltaY) * 0.14);
  if (p.x >= w()) {
    const v = ps.getVisibleRange(),
      mid = (v.to + v.from) / 2,
      s = ((v.to - v.from) * scale) / 2;
    vertical(mid - s, mid + s);
  } else {
    const r = ts.getVisibleLogicalRange(),
      count = (r.to - r.from) * scale;
    horizontal(ts.coordinateToLogical(p.x) - (p.x / w()) * count, count);
  }
};
function sheet(title, body) {
  $("title").textContent = title;
  $("content").innerHTML = body;
  if (!$("sheet").open) $("sheet").showModal();
}
const item = (key, label, value = "") =>
  '<button data-action="' + key + '">' + label + "<b>" + value + "</b></button>";
function settings() {
  sheet(
    "图表设置",
    item("theme", "外观", dark ? "深色" : "浅色") +
      item("stop", "止损示例", candle ? "D1 K 线止损" : "固定止损") +
      item("help", "手势与取价", svg("right")) +
      item("reset", "还原示例") +
      item("license", "第三方声明", svg("right")) +
      "<p>固定样例行情 · 所有修改仅在本页生效，刷新后还原。</p>",
  );
}
$("settings").onclick = settings;
$("frames").onclick = (e) => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.frame) {
    if (frame !== b.dataset.frame) change(b.dataset.frame);
    return;
  }
  sheet(
    "看图周期",
    Object.keys(frames)
      .map((k) => item(k, k, k === frame ? "✓" : ""))
      .join("") + "<p>入场规则保持 H4。切换周期只改变图表。</p>",
  );
};
$("back").onclick = () =>
  sheet(
    "入场规则 · 模拟预览",
    "<p>EURUSD 做空 · H4 收盘低于门槛后市价入场</p>" +
      item("H4", "入场门槛", fmt(rawEntry)) +
      item("root", candle ? "D1 前一根最高价 + 0.3 × ATR14" : "固定止损", fmt(stop())) +
      item("return", "止盈", fmt(take)) +
      item("return", "返回看图", svg("right")),
  );
$("dismiss").onclick = () => $("sheet").close();
$("sheet").onclick = (e) => {
  if (e.target === $("sheet") && e.clientY < $("sheet").getBoundingClientRect().top) $("sheet").close();
};
$("content").onclick = (e) => {
  const action = e.target.closest("button")?.dataset.action;
  if (!action) return;
  if (action === "theme") {
    dark = !dark;
    theme();
    paint();
    return settings();
  }
  if (action === "license") return sheet("第三方声明", $("license").innerHTML);
  if (action === "help")
    return sheet(
      "手势与取价",
      "<p>左右拖动看历史，双指缩放时间。拖动右侧价格刻度调整高度，双击刻度恢复自动。</p><p>轻点或长按 K 线后，从图中任意位置拖动十字线。松手保留，轻点跳转。点下方十字线按钮退出。</p><p>点开、高、低、收精确取价，左右箭头逐根切换。点下方入场 H4、止损 D1 查看对应周期。</p><p>样例中的 D1 止损由上一根日线高点加 0.3 × ATR14 得出，切换至固定止损可试手动回填。</p>",
    );
  $("sheet").close();
  if (action in frames) change(action);
  if (action === "root" && candle) change("D1", true);
  if (action === "stop") {
    if (!candle && rawEntry >= dynamicStop) return note("当前入场价高于动态止损，请先调整");
    candle = !candle;
    if (!candle && fixedStop <= rawEntry) fixedStop = rawEntry + 300;
    tools();
    autoscale();
    readout();
  }
  if (action === "reset") {
    rawEntry = 106780;
    take = 106260;
    fixedStop = 107300;
    candle = true;
    clear();
    change("H4");
    latest();
  }
};
ts.subscribeSizeChange(paint);
ts.subscribeVisibleLogicalRangeChange(paint);
theme();
change(frame);
