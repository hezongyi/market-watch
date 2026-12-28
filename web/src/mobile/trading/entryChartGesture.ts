import type { IChartApi, ISeriesApi, UTCTimestamp } from "lightweight-charts";
import type { Cursor } from "./chartData";
import type { PlanBar } from "./PlanCandleChart";

type Point = { x: number; y: number };
type Input = {
  bars: PlanBar[];
  cursor?: Cursor;
  entry?: { navigated: () => void };
  select: (c?: Cursor) => void;
};
type Range = { from: number; to: number };
const clamp = (n: number, min: number, max: number) => Math.max(min, Math.min(max, n));

// Only the entry viewer owns these events. Never combine native tracking with a second drag recognizer.
export function entryGestures(
  el: HTMLDivElement,
  api: IChartApi,
  series: ISeriesApi<"Candlestick">,
  input: () => Input,
  resetY: () => void,
  refresh: () => void,
  manual: (v: boolean) => void,
) {
  const ts = api.timeScale(),
    ps = api.priceScale("right");
  const width = () => ts.width(),
    height = () => api.panes()[0].getHeight();
  const fingers = new Map<number, Point>();
  let timer = 0,
    lastTap = 0,
    frame = 0,
    drag:
      | {
          type: "axis" | "pan" | "drag";
          p: Point;
          range: Range;
          vertical: Range | null;
          x: number;
          y: number;
          moved: boolean;
        }
      | undefined;
  let pinch: { size: number; center: number; count: number } | undefined;
  const point = (e: MouseEvent) => {
    const b = el.getBoundingClientRect();
    return { x: e.clientX - b.left, y: e.clientY - b.top };
  };
  function choose(x: number, y: number) {
    if (x < 0 || x >= width() || y < 0 || y >= height()) return;
    const logical = ts.coordinateToLogical(x),
      price = series.coordinateToPrice(y);
    const bar = logical == null ? undefined : input().bars[Math.round(logical)];
    if (bar && price != null && price > 0) input().select({ bar, price });
    else input().select();
  }
  let pending: (() => void) | undefined;
  function flush() {
    cancelAnimationFrame(frame);
    const apply = pending;
    pending = undefined;
    apply?.();
  }
  function schedule(apply: () => void) {
    if (!pending) frame = requestAnimationFrame(flush);
    pending = apply;
  }
  function horizontal(from: number, count: number) {
    input().entry?.navigated();
    const total = input().bars.length;
    count = clamp(count, Math.min(6, total + 2), Math.max(total + 3, 38));
    from = clamp(from, Math.min(-0.5, total - count), total + 3 - count);
    ts.setVisibleLogicalRange({ from, to: from + count });
  }
  function vertical(v: Range, ratio: number, dy = 0) {
    const span = (v.to - v.from) * ratio,
      mid = (v.to + v.from) / 2 + dy;
    if (
      !Number.isFinite(span) ||
      span < series.options().priceFormat.minMove * 3 ||
      mid <= span / 2
    )
      return;
    ps.setVisibleRange({ from: mid - span / 2, to: mid + span / 2 });
    manual(true);
    refresh();
  }
  function down(e: PointerEvent) {
    const r = ts.getVisibleLogicalRange();
    if (!r || !width() || e.button !== 0) return;
    clearTimeout(timer);
    const p = point(e);
    fingers.set(e.pointerId, p);
    el.setPointerCapture(e.pointerId);
    if (fingers.size > 1) {
      cancelAnimationFrame(frame);
      pending = undefined;
      drag = undefined;
      const [a, b] = fingers.values(),
        center = ts.coordinateToLogical((a.x + b.x) / 2);
      if (center != null)
        pinch = {
          center,
          count: r.to - r.from,
          size: Math.max(8, Math.hypot(a.x - b.x, a.y - b.y)),
        };
      return;
    }
    const c = input().cursor;
    const x = c ? ts.timeToCoordinate((c.bar.start / 1000) as UTCTimestamp) : null,
      y = c ? series.priceToCoordinate(c.price) : null;
    drag = {
      p,
      range: r,
      vertical: ps.getVisibleRange(),
      x: x ?? p.x,
      y: y ?? p.y,
      moved: false,
      type: p.x >= width() ? "axis" : c && p.y < height() ? "drag" : "pan",
    };
    if (!c && p.x < width() && p.y < height())
      timer = window.setTimeout(() => {
        if (!drag || drag.moved) return;
        choose(p.x, p.y);
        drag.type = "drag";
        drag.moved = true;
      }, 340);
  }
  function move(e: PointerEvent) {
    if (!fingers.has(e.pointerId)) return;
    const p = point(e);
    fingers.set(e.pointerId, p);
    if (pinch) {
      if (fingers.size !== 2) return;
      const [a, b] = fingers.values();
      const n = clamp(
        (pinch.count * pinch.size) / Math.max(8, Math.hypot(a.x - b.x, a.y - b.y)),
        6,
        Math.max(38, input().bars.length + 3),
      );
      const from = pinch.center - ((a.x + b.x) / 2 / width()) * n;
      schedule(() => horizontal(from, n));
      return;
    }
    const d = drag;
    if (!d) return;
    const dx = p.x - d.p.x,
      dy = p.y - d.p.y;
    if (!d.moved && Math.hypot(dx, dy) < (d.type === "drag" ? 1 : 5)) return;
    clearTimeout(timer);
    d.moved = true;
    const v = d.vertical;
    if (d.type === "axis") {
      if (v) schedule(() => vertical(v, Math.exp((2.5 * dy) / height())));
    } else if (d.type === "drag") {
      schedule(() => choose(clamp(d.x + dx, 0, width() - 1), clamp(d.y + dy, 0, height() - 1)));
    } else {
      const n = d.range.to - d.range.from;
      schedule(() => {
        horizontal(d.range.from - (dx / width()) * n, n);
        if (v && !ps.options().autoScale) vertical(v, 1, ((dy * 0.8) / height()) * (v.to - v.from));
      });
    }
  }
  function release(e: PointerEvent) {
    if (!fingers.delete(e.pointerId)) return;
    clearTimeout(timer);
    const d = drag;
    if (!fingers.size) {
      drag = undefined;
      pinch = undefined;
    }
    if (e.type !== "pointerup") {
      cancel();
      return;
    }
    flush();
    if (!d || d.moved) return;
    if (d.type === "axis") {
      const now = performance.now();
      if (lastTap && now - lastTap < 330) {
        resetY();
        lastTap = 0;
      } else lastTap = now;
    } else choose(d.p.x, d.p.y);
  }
  function cancel() {
    clearTimeout(timer);
    cancelAnimationFrame(frame);
    pending = undefined;
    drag = pinch = undefined;
    lastTap = 0;
    for (const id of fingers.keys()) if (el.hasPointerCapture(id)) el.releasePointerCapture(id);
    fingers.clear();
  }
  const ctrl = new AbortController(),
    opt = { capture: true, signal: ctrl.signal };
  el.addEventListener("pointerdown", down, opt);
  el.addEventListener("pointermove", move, opt);
  for (const type of ["pointerup", "pointercancel", "lostpointercapture"] as const)
    el.addEventListener(type, release, opt);
  el.addEventListener("touchstart", (e) => e.preventDefault(), { ...opt, passive: false });
  el.addEventListener("contextmenu", (e) => e.preventDefault(), opt);
  el.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      const p = point(e),
        ratio = Math.exp(Math.sign(e.deltaY) * 0.15),
        v = ps.getVisibleRange();
      if (p.x >= width()) {
        if (v) vertical(v, ratio);
        return;
      }
      const r = ts.getVisibleLogicalRange(),
        i = ts.coordinateToLogical(p.x);
      if (r && i != null) {
        const n = (r.to - r.from) * ratio;
        horizontal(i - (p.x / width()) * n, n);
      }
    },
    { ...opt, passive: false },
  );
  document.addEventListener("visibilitychange", cancel, opt);
  return {
    cancel,
    dispose() {
      cancel();
      ctrl.abort();
    },
  };
}
