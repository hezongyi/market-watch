import { useLayoutEffect, useRef, type MutableRefObject } from "react";
import {
  createChart,
  CandlestickSeries,
  LineSeries,
  CrosshairMode,
  TrackingModeExitMode,
  createSeriesMarkers,
  type Time,
  type IChartApi,
  type ISeriesApi,
  type ISeriesPrimitive,
  type SeriesMarker,
  type LogicalRange,
} from "lightweight-charts";
import { paint, panePlots, timeOf } from "./plots";
import type { Projection } from "./indicators";
import { barTime, anchored, type Bar, type Drawing } from "./model";
import { usePalette } from "../candlePalette";
import { displayZone, displayLocalTime } from "../displayTime";
import { trendAt } from "../trading/PlanCandleChart";
import { useChartGesture } from "../chartGesture";

export type Picked = { bar: Bar; price: number; pane?: number };
export type Level = {
  price: number;
  label: string;
  color: string;
  dashed?: boolean;
  at?: number;
  open?: () => void;
};
export type View = { time: number; before: number; after: number };
export type Actions = {
  latest(): void;
  inspect(): void;
  locate(start: number, end?: number): boolean;
  capture(): View | undefined;
};
type Props = {
  onLine: (d: Drawing) => void;
  bars: Bar[];
  digits: number;
  plots: Projection[];
  volume: boolean;
  focus?: string;
  drawings: Drawing[];
  levels: Level[];
  cursor?: Picked;
  choose: (v?: Picked) => void;
  older: () => void;
  ready: () => void;
  away: (v: boolean) => void;
  commands: MutableRefObject<Actions | undefined>;
  interact: () => void;
  remember: (v: View) => void;
  restore?: View;
};
type Plot = { chart: IChartApi; series: ISeriesApi<"Candlestick"> };
const options = { visible: false, labelVisible: false };
export default function Surface(props: Props) {
  const el = useRef<HTMLDivElement>(null);
  const live = useRef(props);
  live.current = props;
  const { colors } = usePalette();
  const { pointer, down, handlers } = useChartGesture(() =>
    live.current.choose(),
  );
  const engine = useRef<Plot | undefined>(undefined);
  const previous = useRef<Bar[]>([]);
  const restoredOnce = useRef(false);
  const zone = displayZone();
  const { bars, digits, plots, focus, volume, drawings, levels, cursor } =
    props;
  const byTime = useRef(new Map<number, Bar>());
  useLayoutEffect(() => {
    const format = (time: Time) =>
      displayLocalTime(
        byTime.current.get(Number(time) * 1000)?.start ?? Number(time) * 1000,
      );
    const chart = createChart(el.current!, {
      autoSize: true,
      layout: { attributionLogo: true, fontSize: 11 },
      crosshair: {
        mode: CrosshairMode.Normal,
        vertLine: options,
        horzLine: options,
      },
      trackingMode: { exitMode: TrackingModeExitMode.OnNextTap },
      handleScale: {
        pinch: true,
        axisPressedMouseMove: true,
        axisDoubleClickReset: true,
      },
      handleScroll: { vertTouchDrag: true },
      rightPriceScale: {
        alignLabels: true,
        borderVisible: false,
        scaleMargins: { top: 0.12, bottom: 0.12 },
      },
      localization: { timeFormatter: format },
      timeScale: {
        lockVisibleTimeRangeOnResize: true,
        borderVisible: false,
        rightOffset: 4,
        timeVisible: true,
        secondsVisible: false,
        tickMarkFormatter: (t: Time, kind: number) =>
          kind <= 2 ||
          live.current.bars[0]?.end - live.current.bars[0]?.start >= 14400000
            ? format(t).slice(-11, -6)
            : format(t).slice(-5),
      },
    });
    const series = chart.addSeries(CandlestickSeries);
    const scale = chart.timeScale();
    engine.current = { chart, series };
    const visible = (range: LogicalRange | null) => {
      if (!range) return;
      const p = live.current;
      p.away(range.to < p.bars.length - 1);
      if (range.from < 18) p.older();
    };
    scale.subscribeVisibleLogicalRangeChange(visible);
    const primitive: ISeriesPrimitive<Time> = {
      paneViews: () => [
        {
          renderer: () => ({
            draw(target) {
              target.useMediaCoordinateSpace(({ context, mediaSize }) => {
                paint(
                  context,
                  chart,
                  series,
                  live.current.plots,
                  live.current.bars,
                );
                const rows = live.current.levels
                  .flatMap((level) => {
                    if (!level.open || level.at != null) return [];
                    const y = series.priceToCoordinate(level.price);
                    return y == null || y < 0 || y > mediaSize.height
                      ? []
                      : [{ y: Number(y), level }];
                  })
                  .sort((a, b) => a.y - b.y);
                // Keep all actual price lines, even when nearby captions share one row.
                context.save();
                context.font = "600 11px system-ui";
                context.textBaseline = "middle";
                context.textAlign = "left";
                for (let i = 0; i < rows.length;) {
                  const { level, y } = rows[i++];
                  const top = Math.max(11, Math.min(y, mediaSize.height - 11));
                  const labels = [level.label];
                  while (
                    i < rows.length &&
                    Math.min(rows[i].y, mediaSize.height - 11) - top < 21
                  )
                    labels.push(rows[i++].level.label);
                  const text =
                    labels.length === 1
                      ? level.label
                      : level.label.split(" ")[0] +
                        " 等 " +
                        labels.length +
                        " 项";
                  const width = Math.min(
                    mediaSize.width * 0.52,
                    context.measureText(text).width + 14,
                  );
                  context.fillStyle = "#111827e8";
                  context.beginPath();
                  context.roundRect(5, top - 9, width, 18, 4);
                  context.fill();
                  context.fillStyle = level.color;
                  context.fillRect(6, top - 6, 3, 12);
                  context.fillStyle = "#f8fafc";
                  context.fillText(text, 12, top, width - 10);
                }
                context.restore();
              });
            },
          }),
        },
      ],
    };
    series.attachPrimitive(primitive);
    chart.subscribeCrosshairMove((e) => {
      if (
        !e.sourceEvent ||
        !e.point ||
        !e.time ||
        pointer.current !== "touch" ||
        performance.now() - down.current.at < 200
      )
        return;
      const bar = byTime.current.get(Number(e.time) * 1000);
      if (bar)
        live.current.choose({
          bar,
          price: e.paneIndex
            ? +bar.close
            : Number(series.coordinateToPrice(e.point.y)),
          pane: e.paneIndex,
        });
    });
    chart.subscribeClick((e) => {
      const p = live.current;
      if (pointer.current === "pan") return;
      if (p.cursor) {
        p.choose();
        return;
      }
      if (!e.point || !e.time) return;
      if (!e.paneIndex) {
        const hit = p.levels.find(
          (l) =>
            l.open &&
            Math.abs((series.priceToCoordinate(l.price) ?? -100) - e.point!.y) <
              10,
        );
        if (hit) {
          hit.open?.();
          return;
        }
        const i = p.bars.findIndex((b) => timeOf(b) === e.time);
        if (i >= 0)
          for (const d of p.drawings) {
            if (d.binding === "plan") continue;
            const price =
              d.points.length === 1
                ? +d.points[0].price
                : trendAt(p.bars, d.points, i);
            if (
              price != null &&
              Math.abs((series.priceToCoordinate(price) ?? -100) - e.point.y) <
                8
            ) {
              p.onLine(d);
              return;
            }
          }
      }
      const bar = byTime.current.get(Number(e.time) * 1000);
      if (bar)
        p.choose({
          bar,
          price: e.paneIndex
            ? +bar.close
            : Number(series.coordinateToPrice(e.point.y)),
          pane: e.paneIndex,
        });
    });
    props.commands.current = {
      latest() {
        chart.priceScale("right").applyOptions({ autoScale: true });
        scale.scrollToPosition(4, false);
        live.current.choose();
      },
      inspect() {
        const rows = live.current.bars,
          r = scale.getVisibleLogicalRange();
        const bar =
          rows[
            Math.min(
              rows.length - 1,
              Math.max(
                0,
                r ? Math.round((r.from + r.to) / 2) : rows.length - 1,
              ),
            )
          ];
        if (bar) live.current.choose({ bar, price: +bar.close });
      },
      locate(start, end) {
        const rows = live.current.bars,
          i = anchored(rows, start),
          j = end == null ? i : anchored(rows, end);
        if (i < 0 || j < 0) return false;
        const padding = Math.max(5, (52 - (j - i)) / 2);
        scale.setVisibleLogicalRange({ from: i - padding, to: j + padding });
        return true;
      },
      capture() {
        const range = scale.getVisibleLogicalRange(),
          rows = live.current.bars;
        if (!range || !rows.length) return;
        const mid = Math.min(
          rows.length - 1,
          Math.max(0, Math.floor((range.from + range.to) / 2)),
        );
        return {
          time: rows[mid].start,
          before: mid - range.from,
          after: range.to - mid,
        };
      },
    };
    return () => {
      const v = props.commands.current?.capture();
      if (v) props.remember(v);
      scale.unsubscribeVisibleLogicalRangeChange(visible);
      props.commands.current = undefined;
      chart.remove();
      engine.current = undefined;
      previous.current = [];
    };
  }, []);
  useLayoutEffect(() => {
    const { series, chart } = engine.current!;
    chart.applyOptions({
      layout: { background: { color: colors.paper }, textColor: colors.axis },
      grid: {
        vertLines: { visible: false },
        horzLines: { color: colors.grid },
      },
    });
    series.applyOptions({
      priceFormat: { type: "price", precision: digits, minMove: 10 ** -digits },
      borderVisible: colors.outlined,
      borderUpColor: colors.up.stroke,
      borderDownColor: colors.down.stroke,
      upColor: colors.up.fill,
      wickUpColor: colors.up.stroke,
      downColor: colors.down.fill,
      wickDownColor: colors.down.stroke,
    });
  }, [colors, digits, zone]);
  useLayoutEffect(() => {
    const { series, chart } = engine.current!,
      scale = chart.timeScale();
    const old = previous.current,
      range = scale.getVisibleLogicalRange(),
      first = bars.findIndex((b) => b.start === old[0]?.start);
    const candle = (b: Bar) => ({
      time: timeOf(b),
      open: +b.open,
      high: +b.high,
      low: +b.low,
      close: +b.close,
    });
    byTime.current = new Map(bars.map((b) => [barTime(b), b]));
    if (
      old.length &&
      bars.length >= old.length &&
      old.slice(0, -1).every((b, i) => b === bars[i]) &&
      barTime(old.at(-1)!) === barTime(bars[old.length - 1])
    )
      bars.slice(old.length - 1).forEach((b) => series.update(candle(b)));
    else series.setData(bars.map(candle));
    const restored = props.restore,
      mid = restored ? anchored(bars, restored.time) : -1;
    if (!old.length || (!restoredOnce.current && mid >= 0)) {
      if (mid >= 0) restoredOnce.current = true;
      scale.setVisibleLogicalRange(
        restored && mid >= 0
          ? { from: mid - restored.before, to: mid + restored.after }
          : { from: Math.max(0, bars.length - 60), to: bars.length + 3 },
      );
    } else if (
      range &&
      first >= 0 &&
      (first || range.to < old.length - 1 || live.current.cursor)
    ) {
      scale.setVisibleLogicalRange({
        from: range.from + first,
        to: range.to + first,
      });
    }
    previous.current = bars;
    const raf = requestAnimationFrame(() => live.current.ready());
    return () => cancelAnimationFrame(raf);
  }, [bars]);
  useLayoutEffect(() => {
    const { chart } = engine.current!;
    const drop = panePlots(chart, bars, plots, volume, digits, focus);
    return () => {
      if (engine.current?.chart === chart) drop();
    };
  }, [plots, volume, focus, bars, digits]);
  useLayoutEffect(() => {
    const { chart, series } = engine.current!;
    const markers: SeriesMarker<Time>[] = [];
    const prices = levels.flatMap((l) => {
      if (!Number.isFinite(l.price)) return [];
      if (l.at != null) {
        const i = anchored(bars, l.at);
        if (i >= 0)
          markers.push({
            time: timeOf(bars[i]),
            position: "atPriceMiddle",
            price: l.price,
            shape: "circle",
            color: l.color,
            text: l.label,
          });
        return [];
      }
      return [
        series.createPriceLine({
          price: l.price,
          title: l.open ? "" : l.label,
          lineWidth: 1,
          lineStyle: l.dashed ? 2 : 0,
          color: l.color,
          axisLabelVisible: true,
        }),
      ];
    });
    const lines = drawings.flatMap((d) => {
      const pt = d.points[0];
      if (!pt) return [];
      if (d.points.length === 1) {
        prices.push(
          series.createPriceLine({
            price: +pt.price,
            lineStyle: 2,
            lineWidth: 1,
            color: "#388ff5",
            axisLabelVisible: true,
          }),
        );
        return [];
      }
      const start = bars.find((b) => b.start === pt.start),
        end = trendAt(bars, d.points, bars.length - 1);
      if (!start || !end) return [];
      const line = chart.addSeries(LineSeries, {
        color: d.binding === "plan" ? "#b67e24" : "#398ff3",
        lineStyle: d.binding === "plan" ? 2 : 0,
        lineWidth: 2,
        priceLineVisible: false,
        lastValueVisible: false,
        crosshairMarkerVisible: false,
        autoscaleInfoProvider: () => null,
      });
      line.setData([
        { time: timeOf(start), value: +pt.price },
        { time: timeOf(bars.at(-1)!), value: end },
      ]);
      for (const point of d.points) {
        const bar = bars.find((b) => b.start === point.start);
        if (bar)
          markers.push({
            time: timeOf(bar),
            price: +point.price,
            position: "atPriceMiddle",
            color: "#4198ff",
            shape: "circle",
          });
      }
      return [line];
    });
    const marks = createSeriesMarkers(
      series,
      markers.sort((a, b) => Number(a.time) - Number(b.time)),
      { autoScale: false },
    );
    return () => {
      if (!engine.current) return;
      marks.detach();
      prices.forEach((l) => series.removePriceLine(l));
      lines.forEach((l) => chart.removeSeries(l));
    };
  }, [levels, bars, drawings]);
  useLayoutEffect(() => {
    const { chart, series } = engine.current!;
    const line = {
      visible: !!cursor,
      labelVisible: !!cursor,
      color: colors.axis,
    };
    chart.applyOptions({ crosshair: { vertLine: line, horzLine: line } });
    if (!cursor) {
      chart.clearCrosshairPosition();
      return;
    }
    if (cursor.pane) return;
    // Auto-size changes the price scale after the inspector and panes mount.
    // Reproject the selected price after layout, never reuse the old pixel Y.
    let raf = 0;
    const align = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        if (engine.current?.chart === chart)
          chart.setCrosshairPosition(cursor.price, timeOf(cursor.bar), series);
      });
    };
    const observer = new ResizeObserver(align);
    observer.observe(el.current!);
    align();
    return () => {
      observer.disconnect();
      cancelAnimationFrame(raf);
    };
  }, [cursor, colors, bars, plots, focus, volume]);
  return (
    <div
      ref={el}
      className="lc-surface"
      data-bars={bars.length}
      data-price={cursor?.price}
      {...handlers}
      onPointerDownCapture={(e) => {
        handlers.onPointerDownCapture(e);
        restoredOnce.current = true;
        props.interact();
      }}
    />
  );
}
