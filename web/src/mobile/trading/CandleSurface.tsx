import { entryGestures } from "./entryChartGesture";
import { useChartGesture } from "../chartGesture";
import { usePalette } from "../candlePalette";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { displayLocalTime, displayOffset, displayZone } from "../displayTime";
import { trendAt, type PlanBar } from "./PlanCandleChart";
import type { ExitLinePoint } from "./trading";
import { signature, type Cursor, type Level } from "./chartData";
import type { IChartApi, ISeriesApi, UTCTimestamp, Time } from "lightweight-charts";

export type PlotView = {
  stamp: number;
  from: number;
  to: number;
  scale?: { from: number; to: number };
};
type Props = {
  bars: PlanBar[];
  levels: Level[];
  digits: number;
  points?: ExitLinePoint[];
  cursor?: Cursor;
  select: (c?: Cursor) => void;
  fail: () => void;
  older?: () => void;
  clipped?: (v: string) => void;
  controls?: React.MutableRefObject<Commands | undefined>;
  anchor?: boolean;
  editing?: { anchors?: ExitLinePoint[]; candidate?: number; view?: PlotView; ready(): void };
  entry?: {
    navigated: () => void;
    frame: string;
    focus?: number;
    sequence: number;
    manual: (yes: boolean) => void;
  };
};
export type Commands = {
  zoom: (factor: number) => void;
  reset: (all: boolean) => void;
  inspect: () => void;
  center?: () => number | undefined;
  snapshot?: () => PlotView | undefined;
  auto?: () => void;
  fit?: () => void;
};
const time = (b: PlanBar) => (b.start / 1000) as UTCTimestamp;
const millis = (t: Time) => Number(t) * 1000;

export default function CandleSurface(props: Props) {
  const ref = useRef<HTMLDivElement>(null);
  const latest = useRef(props);
  latest.current = props;
  const [engine, ready] = useState<{
    chart: IChartApi;
    series: ISeriesApi<"Candlestick">;
    trend: ISeriesApi<"Line">;
    markers: import("lightweight-charts").ISeriesMarkersPluginApi<Time>;
    refresh: () => void;
  }>();
  const { colors } = usePalette();
  const [theme, setTheme] = useState(0);
  const [layout, resized] = useState(0);
  const { bars, levels, points, cursor, digits, anchor } = props;
  const labels = useRef<import("lightweight-charts").IPriceLine[]>([]);
  const byTime = useRef(new Map<number, PlanBar>());
  // Pointer movement during a pinch or pan must never select a candle.
  const { pointer, down, handlers } = useChartGesture(() => {
    if (!anchor && cursor) props.select();
  });
  const gestures = useRef<ReturnType<typeof entryGestures> | undefined>(undefined);
  const lastPosition = useRef<number | undefined>(undefined);
  const previousFrame = useRef<number | undefined>(undefined);
  const [projection, reproject] = useState(0);
  const previous = useRef<PlanBar[]>([]);
  const include = useRef(true),
    all = useRef(false);
  const zone = displayZone();
  useEffect(() => {
    const el = ref.current!;
    let disposed = false,
      chart: IChartApi | undefined,
      frame = 0,
      touchFrame = 0;
    const observer = new MutationObserver(() => setTheme((v) => v + 1));
    observer.observe(el.closest(".mobile-app") ?? document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme", "class"],
    });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["style"] });
    void import("lightweight-charts")
      .then((lib) => {
        if (disposed) return;
        const entry = !!latest.current.entry;
        const api = (chart = lib.createChart(el, {
          autoSize: true,
          layout: { attributionLogo: !entry },
          crosshair: { mode: lib.CrosshairMode.Normal },
          trackingMode: { exitMode: lib.TrackingModeExitMode.OnNextTap },
          handleScroll: entry ? false : { vertTouchDrag: false },
          handleScale: entry ? false : { pinch: true },
          rightPriceScale: {
            minimumWidth: entry ? 58 : 0,
            borderVisible: false,
            scaleMargins: { top: 0.1, bottom: 0.1 },
            alignLabels: true,
          },
          timeScale: {
            lockVisibleTimeRangeOnResize: true,
            borderVisible: false,
            rightOffset: 2,
            timeVisible: true,
            secondsVisible: false,
            fixLeftEdge: false,
          },
        }));
        const series = api.addSeries(lib.CandlestickSeries, {
          priceLineVisible: false,
          lastValueVisible: false,
          borderVisible: false,
          autoscaleInfoProvider: (original: () => import("lightweight-charts").AutoscaleInfo | null) => {
            const info = original();
            if (!include.current || !info?.priceRange) return info;
            const { minValue: min, maxValue: max } = info.priceRange;
            const prices = latest.current.levels
              .map((l) => l.price)
              .filter(
                (price) =>
                  !entry ||
                  all.current ||
                  (price >= min - (max - min) * 0.5 && price <= max + (max - min) * 0.5),
              );
            const low = Math.min(min, ...prices),
              high = Math.max(max, ...prices);
            if (all.current || high - low <= 3 * Math.max(max - min, 10 ** -latest.current.digits))
              info.priceRange = { minValue: low, maxValue: high };
            return info;
          },
        });
        const trend = api.addSeries(lib.LineSeries, {
          lineWidth: 2,
          priceLineVisible: false,
          lastValueVisible: false,
          crosshairMarkerVisible: false,
          autoscaleInfoProvider: () => null,
        });
        const scale = api.timeScale();
        scale.subscribeSizeChange(() => resized((n) => n + 1));
        const refresh = () => {
          cancelAnimationFrame(frame);
          frame = requestAnimationFrame(() => {
            if (disposed) return;
            const p = latest.current,
              range = scale.getVisibleLogicalRange();
            if (!range) return;
            if (range.from < 30) p.older?.();
            const hidden = p.levels.flatMap((l) => {
              const y = series.priceToCoordinate(l.price);
              return y != null && (y < 0 || y > api.panes()[0].getHeight())
                ? [(y < 0 ? "↑" : "↓") + l.label]
                : [];
            });
            p.clipped?.(hidden.join(" "));
            if (entry && (p.cursor || p.editing)) reproject((n) => n + 1);
            if (!entry && p.cursor && !p.anchor) {
              const x = scale.timeToCoordinate(time(p.cursor.bar));
              if (x === null || x < 0 || x > scale.width()) p.select();
            }
          });
        };
        scale.subscribeVisibleLogicalRangeChange(refresh);
        if (!entry)
          api.subscribeCrosshairMove((e) => {
            if (!e.sourceEvent || pointer.current !== "touch" || performance.now() - down.current.at < 200)
              return;
            const b = e.time && byTime.current.get(millis(e.time)),
              price = e.point && series.coordinateToPrice(e.point.y);
            cancelAnimationFrame(touchFrame);
            touchFrame = requestAnimationFrame(() => {
              if (pointer.current === "touch")
                latest.current.select(b && price && price > 0 ? { bar: b, price: +price } : undefined);
            });
          });
        if (!entry)
          api.subscribeClick((e) => {
            if (pointer.current === "pan") return;
            cancelAnimationFrame(touchFrame);
            if (!e.point || !e.time) {
              if (!latest.current.anchor) latest.current.select();
              return;
            }
            if (latest.current.cursor && !latest.current.anchor) {
              latest.current.select();
              return;
            }
            const bar = byTime.current.get(millis(e.time)),
              price = series.coordinateToPrice(e.point.y);
            if (bar && price && price > 0) latest.current.select({ bar, price: +price });
          });
        function auto(show = false) {
          include.current = true;
          all.current = show;
          api.priceScale("right").setAutoScale(true);
          latest.current.entry?.manual(false);
          series.applyOptions({});
          refresh();
        }
        if (entry)
          gestures.current = entryGestures(
            el,
            api,
            series,
            () => latest.current,
            () => auto(),
            refresh,
            (yes) => latest.current.entry?.manual(yes),
          );
        if (latest.current.controls)
          latest.current.controls.current = {
            auto: () => auto(),
            fit: () => auto(true),
            snapshot() {
              const range = scale.getVisibleLogicalRange();
              const rows = latest.current.bars;
              if (!range || !rows.length) return;
              const i = Math.max(0, Math.min(rows.length - 1, Math.round((range.from + range.to) / 2)));
              const ps = api.priceScale("right");
              return {
                stamp: rows[i].start,
                from: range.from - i,
                to: range.to - i,
                scale: ps.options().autoScale ? undefined : (ps.getVisibleRange() ?? undefined),
              };
            },
            center() {
              const range = scale.getVisibleLogicalRange();
              if (!range || range.to >= latest.current.bars.length - 1) return;
              const center = scale.coordinateToLogical(scale.width() / 2);
              if (center == null) return;
              return latest.current.bars[Math.max(0, Math.round(center))]?.start;
            },
            zoom(factor) {
              latest.current.entry?.navigated();
              include.current = false;
              const range = scale.getVisibleLogicalRange();
              if (!range) return;
              const count = Math.min(
                Math.max(6, (range.to - range.from) * factor),
                Math.max(36, latest.current.bars.length + 4),
              );
              const pivot = latest.current.cursor ? scale.timeToIndex(time(latest.current.cursor.bar)) : null;
              const end = pivot === null ? +range.to : pivot + count / 2;
              scale.setVisibleLogicalRange({ from: end - count, to: end });
            },
            reset(show) {
              if (entry) auto(show);
              all.current = show;
              include.current = true;
              api.priceScale("right").applyOptions({ autoScale: true });
              const n = latest.current.bars.length;
              scale.setVisibleLogicalRange({ from: Math.max(0, n - 36), to: n + 1 });
              series.applyOptions({});
              refresh();
            },
            inspect() {
              const rows = latest.current.bars;
              const center = scale.coordinateToLogical(scale.width() / 2);
              const i =
                entry && center != null
                  ? Math.max(0, Math.min(rows.length - 1, Math.round(center)))
                  : Math.min(rows.length - 1, Math.floor(scale.getVisibleLogicalRange()?.to ?? rows.length));
              if (rows[i]) latest.current.select({ bar: rows[i], price: +rows[i].close });
            },
          };
        ready({
          chart: api,
          series,
          trend,
          refresh,
          markers: lib.createSeriesMarkers(series, [], { autoScale: false }),
        });
      })
      .catch(() => {
        if (!disposed) latest.current.fail();
      });
    return () => {
      disposed = true;
      observer.disconnect();
      cancelAnimationFrame(frame);
      cancelAnimationFrame(touchFrame);
      gestures.current?.dispose();
      chart?.remove();
      if (latest.current.controls) latest.current.controls.current = undefined;
    };
  }, []);
  useLayoutEffect(() => {
    if (!engine) return;
    const { chart, series, trend } = engine;
    const style = getComputedStyle(ref.current!);
    chart.applyOptions({
      layout: {
        background: { color: colors.paper },
        textColor: colors.axis,
        fontSize: Math.min(15, Math.round(parseFloat(style.fontSize) * 0.86)),
      },
      grid: { vertLines: { visible: false }, horzLines: { color: colors.grid } },
      localization: {
        timeFormatter: (t: Time) =>
          latest.current.entry
            ? displayLocalTime(millis(t)).slice(-11)
            : displayLocalTime(millis(t)) + " " + displayOffset(millis(t)),
      },
      timeScale: {
        tickMarkFormatter: (t: Time) => {
          const label = displayLocalTime(millis(t)).slice(-11);
          const view = latest.current.entry;
          return !view
            ? label
            : ["D1", "W1", "MN", "H4"].includes(view.frame)
              ? label.slice(0, 5)
              : label.slice(-5);
        },
      },
      crosshair: {
        vertLine: { color: colors.axis, visible: !!cursor, labelVisible: !!cursor },
        horzLine: { color: colors.axis, visible: !!cursor, labelVisible: false },
      },
    });
    const priceFormat = { type: "price" as const, precision: digits, minMove: 10 ** -digits };
    series.applyOptions({
      priceFormat,
      borderVisible: colors.outlined,
      borderUpColor: colors.up.stroke,
      borderDownColor: colors.down.stroke,
      upColor: colors.up.fill,
      wickUpColor: colors.up.stroke,
      downColor: colors.down.fill,
      wickDownColor: colors.down.stroke,
    });
    trend.applyOptions({ priceFormat, color: style.getPropertyValue("--accent").trim() });
  }, [engine, colors, theme, digits, zone, !!cursor, props.entry?.frame]);
  useLayoutEffect(() => {
    if (!engine) return;
    const { series, chart, refresh } = engine;
    const scale = chart.timeScale(),
      old = previous.current,
      range = scale.getVisibleLogicalRange();
    const preserve = old.length && range && (range.to < old.length - 1 || latest.current.cursor);
    const ohlc = (b: PlanBar) => ({
      time: time(b),
      open: +b.open,
      high: +b.high,
      low: +b.low,
      close: +b.close,
    });
    if (old !== bars) {
      const append =
        old.length > 0 &&
        bars.length >= old.length &&
        old.every((b, i) => b === bars[i] || signature(b) === signature(bars[i]));
      if (append) {
        for (const b of bars.slice(old.length)) {
          series.update(ohlc(b));
          byTime.current.set(b.start, b);
        }
      } else {
        byTime.current = new Map(bars.map((b) => [b.start, b]));
        series.setData(bars.map(ohlc));
      }
    }
    const view = latest.current.entry;
    if (view && previousFrame.current !== view.sequence) {
      gestures.current?.cancel();
      previousFrame.current = view.sequence;
      latest.current.controls?.current?.auto?.();
      const at = view.focus ?? (view.sequence === 0 ? levels.find((l) => l.at)?.at : undefined);
      const i = at === undefined ? -1 : bars.findIndex((b) => b.start <= at && at < b.end);
      const end = i < 0 ? bars.length + 1 : Math.min(bars.length + 1, i + 18);
      const saved = latest.current.editing?.view;
      const position = saved && bars.findIndex((b) => b.start === saved.stamp);
      if (saved && position != null && position >= 0) {
        scale.setVisibleLogicalRange({ from: position + saved.from, to: position + saved.to });
        if (saved.scale) {
          chart.priceScale("right").setAutoScale(false);
          chart.priceScale("right").setVisibleRange(saved.scale);
          view.manual(true);
        }
      } else if (i >= 0 && view.sequence > 0 && !latest.current.cursor) {
        // Center on the same candle even when the older page has not arrived.
        // Clamping the left edge here would move the center after prepending.
        const radius = Math.min(18, Math.max(2, Math.floor(bars.length / 2)));
        scale.setVisibleLogicalRange({ from: i - radius, to: i + radius });
      } else {
        scale.setVisibleLogicalRange({ from: Math.max(-0.5, end - 37), to: Math.max(1, end) });
      }
    } else if (!old.length) {
      const n = bars.length;
      const first = levels.find((l) => l.at)?.at;
      const startIndex = first ? bars.findIndex((b) => b.start <= first && first < b.end) : -1;
      scale.setVisibleLogicalRange({
        from: Math.max(0, Math.min(n - 36, startIndex < 0 ? n : startIndex - 3)),
        to: n + 1,
      });
    } else if (view && !preserve && range && bars.at(-1)?.start !== old.at(-1)?.start) {
      // Follow newly closed candles without undoing the user's horizontal zoom.
      const to = bars.length + 1;
      scale.setVisibleLogicalRange({ from: to - (range.to - range.from), to });
    } else if (preserve && range) {
      const index = Math.max(0, Math.min(old.length - 1, Math.floor(range.to)));
      const nextIndex = bars.findIndex((b) => b.start === old[index].start);
      const offset = nextIndex < 0 ? 0 : nextIndex - index;
      scale.setVisibleLogicalRange({ from: range.from + offset, to: range.to + offset });
    }
    previous.current = bars;
    latest.current.editing?.ready();
    refresh();
  }, [bars, engine, props.entry?.sequence]);
  const pointKey = JSON.stringify(points);
  useLayoutEffect(() => {
    if (!engine) return;
    const { trend, refresh } = engine;
    const start = points?.length === 2 ? bars.findIndex((b) => b.start === points[0].start) : -1;
    const end = points && trendAt(bars, points, bars.length - 1);
    trend.applyOptions({ lineStyle: props.editing?.candidate != null ? 2 : 0 });
    trend.setData(
      start >= 0 && end && end > 0 && points
        ? [
            { time: time(bars[start]), value: +points[0].price },
            { time: time(bars[bars.length - 1]), value: end },
          ]
        : [],
    );
    refresh();
  }, [engine, bars, pointKey, props.editing?.candidate]);
  const levelKey = JSON.stringify(levels);
  useLayoutEffect(() => {
    if (!engine) return;
    const css = getComputedStyle(ref.current!);
    const marks = levels.flatMap((l) => {
      const b = l.at && bars.find((b) => b.start <= l.at! && l.at! < b.end && !b.session_conflict);
      return b
        ? [
            {
              time: time(b),
              price: l.markerPrice ?? l.price,
              color: css.getPropertyValue("--" + l.color).trim(),
              shape: "circle" as const,
              position: "atPriceMiddle" as const,
            },
          ]
        : [];
    });
    for (const p of props.editing ? [] : (points ?? [])) {
      const b = byTime.current.get(p.start);
      if (b)
        marks.push({
          time: time(b),
          price: +p.price,
          color: css.getPropertyValue("--accent").trim(),
          shape: "circle",
          position: "atPriceMiddle",
        });
    }
    engine.markers.setMarkers(marks.sort((a, b) => a.time - b.time));
    ref.current!.dataset.markers = String(marks.length);
  }, [engine, levelKey, bars, pointKey, theme, !!props.editing]);
  useLayoutEffect(() => {
    if (!engine) return;
    const { chart, series, refresh } = engine;
    const styles = getComputedStyle(ref.current!);
    const lines = (labels.current = levels.map((l) =>
      series.createPriceLine({
        price: l.price,
        color: styles.getPropertyValue("--" + l.color).trim(),
        title: l.label,
        lineWidth: 1,
        lineStyle: 2,
        axisLabelVisible: true,
      }),
    ));
    refresh();
    return () => {
      if (ref.current && chart) lines.forEach((l) => series.removePriceLine(l));
    };
  }, [engine, levelKey, theme]);
  useLayoutEffect(() => {
    if (!engine) return;
    const { chart, series } = engine;
    const y = cursor ? series.priceToCoordinate(cursor.price) : null;
    const gap = Math.ceil(parseFloat(getComputedStyle(ref.current!).fontSize) * 1.6);
    for (const line of labels.current) {
      const pos = series.priceToCoordinate(line.options().price);
      const show = pos == null || y == null || Math.abs(pos - y) > gap;
      if (show !== line.options().axisLabelVisible) line.applyOptions({ axisLabelVisible: show });
    }
    if (!cursor) {
      lastPosition.current = undefined;
      chart.clearCrosshairPosition();
      return;
    }
    const scale = chart.timeScale(),
      stamp = time(cursor.bar);
    const x = scale.timeToCoordinate(stamp);
    if (
      x != null &&
      (x < 0 || x > scale.width()) &&
      (!latest.current.entry || cursor.bar.start !== lastPosition.current)
    ) {
      const i = bars.findIndex((b) => b.start === cursor.bar.start);
      if (i >= 0) scale.setVisibleLogicalRange({ from: i - 18, to: i + 18 });
    }
    lastPosition.current = cursor.bar.start;
    // Keep the exact selected tick. The native label converts the rounded
    // pixel coordinate back to price, which can differ by several ticks.
    const position = () => {
      chart.setCrosshairPosition(cursor.price, stamp, series);
      const px = series.priceToCoordinate(cursor.price);
      if (latest.current.entry) {
        const cx = scale.timeToCoordinate(stamp);
        ref.current?.style.setProperty("--cursor-x", (cx ?? -50) + "px");
        if (ref.current)
          ref.current.dataset.inview = String(
            cx != null &&
              cx >= 0 &&
              cx <= scale.width() &&
              px != null &&
              px >= 0 &&
              px < chart.panes()[0].getHeight(),
          );
      }
      if (px !== null)
        ref.current?.style.setProperty(
          "--cursor-y",
          Math.max(12, Math.min(chart.panes()[0].getHeight() - 12, px)) + "px",
        );
    };
    position();
    // Canvas autoscale is resolved on the following frame after a resize.
    const frame = requestAnimationFrame(position);
    return () => cancelAnimationFrame(frame);
  }, [engine, cursor?.bar.start, cursor?.price, bars, levelKey, theme, layout, projection]);
  // The chart owns its canvas. HTML markers are projected from UTC time and
  // price, never read back as order data.
  const overlay = useRef<HTMLDivElement>(null);
  const anchors = props.editing?.anchors;
  const anchorKey = JSON.stringify(anchors);
  useLayoutEffect(() => {
    if (!engine || !props.editing || !overlay.current) return;
    const { chart, series } = engine,
      scale = chart.timeScale(),
      layer = overlay.current;
    const position = () => {
      const height = chart.panes()[0].getHeight();
      Array.from(layer.children).forEach((element, i) => {
        const el = element as HTMLElement,
          point = anchors?.[i];
        const x = point ? scale.timeToCoordinate((point.start / 1000) as UTCTimestamp) : null;
        const y = point ? series.priceToCoordinate(+point.price) : null;
        el.hidden = x == null || y == null || x < 0 || x > scale.width() || y < 0 || y > height;
        if (!el.hidden) {
          el.style.left = x + "px";
          el.style.top = y + "px";
          el.dataset.below = String(y! < 30);
        }
      });
    };
    position();
    const frame = requestAnimationFrame(position);
    return () => cancelAnimationFrame(frame);
  }, [engine, anchorKey, layout, projection, bars, !!props.editing]);
  return (
    <>
      <div
        className="trade-canvas"
        ref={ref}
        data-price={cursor?.price.toFixed(digits)}
        data-ready={!!engine}
        data-view-frame={props.entry?.frame}
        data-base-ui-swipe-ignore
        {...(props.entry ? {} : handlers)}
        onWheel={props.entry ? undefined : () => (include.current = false)}
        onTouchMove={props.entry ? undefined : () => (include.current = false)}
        onPointerMove={(e) => {
          if (!props.entry && e.buttons) include.current = false;
        }}
      />
      {props.editing && (
        <div className="trend-marks" ref={overlay} aria-hidden>
          {["A", "B"].map((name, i) => (
            <span key={name} data-candidate={i === props.editing?.candidate}>
              <b>{name}</b>
            </span>
          ))}
        </div>
      )}
    </>
  );
}
