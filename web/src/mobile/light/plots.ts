import { studyDigits } from "./readouts";
import {
  LineSeries,
  HistogramSeries,
  type IChartApi,
  type ISeriesApi,
  type UTCTimestamp,
  type SeriesType,
} from "lightweight-charts";
import { paioObjects } from "mw-chart:paio-display";
import { nrBreakoutObjects } from "mw-chart:nr-breakout-display";
import type { Projection } from "./indicators";
import { barTime, type Bar } from "./model";

export const timeOf = (bar: Bar) => (barTime(bar) / 1000) as UTCTimestamp;
const ink = ["#3797ef", "#f4a045", "#aa79e9", "#00b69a"];
export function panePlots(
  chart: IChartApi,
  bars: Bar[],
  projections: Projection[],
  volume: boolean,
  digits: number,
  focus?: string,
) {
  const lines: ISeriesApi<SeriesType>[] = [];
  let pane = 0;
  const index = new Map(bars.map((b, i) => [barTime(b), i]));
  const options = {
    priceLineVisible: false,
    lastValueVisible: false,
    crosshairMarkerVisible: false,
  };
  const add = (series: ISeriesApi<SeriesType>) => {
    lines.push(series);
    return series;
  };
  for (const { study, meta, rows, offsets } of projections) {
    if (study.collapsed || (focus && focus !== study.id && meta.pane === "sub"))
      continue;
    const sub = meta.pane === "sub";
    if (sub) pane++;
    const name = study.name;
    const precision = studyDigits(name, digits);
    const count =
      name === "NR4_NR7_BREAKOUT_V1"
        ? 0
        : name === "ROLLING_RANGE_SQUEEZE"
          ? 1
          : name === "SUPERTREND_PINE_V1"
            ? 2
            : (rows[0]?.values.length ?? 0);
    for (let i = 0; i < count; i++) {
      const offset = offsets["plot" + i] || 0;
      const points = rows.flatMap((row) => {
        const start = index.get(row.time),
          bar = start == null ? null : bars[start + offset];
        if (!bar) return [];
        const v = row.values[i],
          time = timeOf(bar);
        return [
          typeof v === "number" && Number.isFinite(v)
            ? { time, value: v }
            : { time },
        ];
      });
      const hist = meta.series[i]?.type === "histogram";
      const color =
        name === "SUPERTREND_PINE_V1"
          ? ["#4caf50", "#ff5252"][i]
          : name === "SWING_SR_V1"
            ? i < 2
              ? "#f23645"
              : "#00bcd4"
            : name === "ROLLING_RANGE_SQUEEZE"
              ? String(study.inputs.sma_color || ink[0])
              : ink[i % ink.length];
      const series = hist
        ? add(
            chart.addSeries(
              HistogramSeries,
              {
                ...options,
                color,
                priceFormat: {
                  type: "price",
                  precision,
                  minMove: 10 ** -precision,
                },
              },
              pane,
            ),
          )
        : add(
            chart.addSeries(
              LineSeries,
              {
                ...options,
                color,
                lineWidth: 2,
                ...(name === "SWING_SR_V1"
                  ? {
                      lineVisible: false,
                      pointMarkersVisible: true,
                      pointMarkersRadius: 2,
                    }
                  : {}),
                priceFormat: {
                  type: "price",
                  precision,
                  minMove: 10 ** -precision,
                },
              },
              pane,
            ),
          );
      series.setData(points);
      if (i === 0)
        for (const v of meta.levels || [])
          series.createPriceLine({
            price: v,
            color: "#8594a8",
            lineWidth: 1,
            lineStyle: 2,
            axisLabelVisible: true,
          });
    }
  }
  if (volume && !focus && bars.some((b) => b.volume != null)) {
    const series = add(
      chart.addSeries(
        HistogramSeries,
        { ...options, color: ink[0], priceFormat: { type: "volume" } },
        ++pane,
      ),
    );
    series.setData(
      bars.map((b) =>
        b.volume == null
          ? { time: timeOf(b) }
          : {
              time: timeOf(b),
              value: Number(b.volume),
              color: +b.close >= +b.open ? "#20a68cb0" : "#ef5350b0",
            },
      ),
    );
  }
  chart.panes()[0].setStretchFactor(focus ? 1 : Math.max(3, pane * 1.5));
  if (focus) chart.panes()[1]?.setStretchFactor(3);
  return () => {
    for (const s of lines) chart.removeSeries(s);
  };
}
type Point = { time: number; price: number };
type Shape = {
  shape: string;
  points: Point[];
  properties: Record<string, any>;
  text?: string;
};
// Project only backend-produced objects. Geometry is evaluated in current media pixels.
export function paint(
  ctx: CanvasRenderingContext2D,
  chart: IChartApi,
  series: ISeriesApi<"Candlestick">,
  projections: Projection[],
  bars: Bar[],
) {
  const scale = chart.timeScale(),
    w = scale.width(),
    h = chart.panes()[0].getHeight();
  const y = (price: number) => series.priceToCoordinate(price);
  const x = (time: number) => scale.timeToCoordinate(time as UTCTimestamp);
  const placed: { x: number; y: number; width: number }[] = [];
  ctx.save();
  ctx.beginPath();
  ctx.rect(0, 0, w, h);
  ctx.clip();
  function render(obj: Shape) {
    const [a, b] = obj.points,
      p = obj.properties;
    const ax = x(a.time),
      ay = y(a.price);
    if (ay == null) return;
    if (obj.shape === "text") {
      if (ax == null || ax < 0 || ax > w || ay < 0 || ay > h) return;
      const text = obj.text?.trim() || "";
      ctx.font = "600 " + (p.fontsize || 11) + "px system-ui";
      ctx.textAlign = "center";
      const width = ctx.measureText(text).width + 4;
      const left = Math.min(w - width / 2, Math.max(width / 2, ax));
      const top = [ay, ay - 15, ay + 15, ay - 30, ay + 30].find(
        (t) =>
          t >= 12 &&
          t < h - 2 &&
          !placed.some(
            (b) =>
              Math.abs(t - b.y) < 14 &&
              Math.abs(left - b.x) < (width + b.width) / 2,
          ),
      );
      if (top === undefined) return;
      placed.push({ x: left, y: top, width });
      if (p.backgroundColor) {
        ctx.fillStyle = p.backgroundColor;
        ctx.fillRect(left - width / 2, top - 12, width, 16);
      }
      ctx.fillStyle = p.color || "#788799";
      ctx.fillText(text, left, top);
      return;
    }
    const bx = x(b.time),
      by = y(b.price);
    if (by == null || a.time > timeOf(bars.at(-1)!) || b.time < timeOf(bars[0]))
      return;
    const left = ax ?? (a.time < timeOf(bars[0]) ? 0 : null),
      right = bx ?? (b.time > timeOf(bars.at(-1)!) ? w : null);
    if (left == null || right == null || right < 0 || left > w) return;
    ctx.lineWidth = p.linewidth || 1;
    ctx.strokeStyle = p.linecolor || p.color || "transparent";
    ctx.setLineDash(p.linestyle === 1 ? [1, 3] : p.linestyle ? [4, 3] : []);
    if (obj.shape === "rectangle") {
      ctx.fillStyle = p.backgroundColor || "transparent";
      ctx.fillRect(left, ay, right - left, by - ay);
      if (p.linewidth) ctx.strokeRect(left, ay, right - left, by - ay);
    } else {
      ctx.beginPath();
      ctx.moveTo(left, ay);
      ctx.lineTo(right, by);
      ctx.stroke();
    }
  }
  for (const { study, presentation: p, rows } of projections) {
    if (study.collapsed) continue;
    const inputs = study.inputs;
    if (study.name === "PAIO_V1") {
      const pane = {
        getHeight: () => h,
        getMainSourcePriceScale: () => ({
          getVisiblePriceRange: () => ({
            from: series.coordinateToPrice(h),
            to: series.coordinateToPrice(0),
          }),
        }),
      };
      paioObjects(p, inputs, { getPanes: () => [pane] }).forEach(render);
    } else if (study.name === "NR4_NR7_BREAKOUT_V1")
      nrBreakoutObjects(rows, inputs).forEach(render);
    else if (study.name === "ROLLING_RANGE_SQUEEZE") {
      for (const box of p?.boxes || []) {
        const prefix = box.kind === "first" ? "first" : "next";
        render({
          shape: "rectangle",
          points: [
            { time: box.left_chart_time / 1000, price: box.top },
            { time: box.right_chart_time / 1000, price: box.bottom },
          ],
          properties: {
            linewidth: 2,
            color: inputs[prefix + "_border_color"],
            backgroundColor: inputs[prefix + "_fill_color"],
          },
        });
      }
      for (const label of p?.labels || [])
        render({
          shape: "text",
          points: [{ time: label.chart_time / 1000, price: label.price }],
          properties: {
            color: inputs.label_text_color,
            backgroundColor: inputs.label_bg_color,
          },
          text: label.text,
        });
    } else if (study.name === "SWING_SR_V1") {
      for (const side of ["high", "low"]) {
        const pivot = p?.current?.[side];
        if (pivot) {
          const price = +pivot.price,
            from = (pivot.pivot_chart_time ?? pivot.pivot_time) / 1000;
          const end = bars.find((b) => b.start === p.as_of_bar_time);
          if (end && from < timeOf(end))
            render({
              shape: "trend_line",
              points: [
                { time: from, price },
                { time: timeOf(end), price },
              ],
              properties: {
                linecolor: side === "high" ? "#ef5350" : "#00bcd4",
                linewidth: 2,
              },
            });
          render({
            shape: "text",
            points: [
              {
                time: (pivot.pivot_chart_time ?? pivot.pivot_time) / 1000,
                price: pivot.price,
              },
            ],
            properties: { color: side === "high" ? "#ef5350" : "#00bcd4" },
            text: String(pivot.price),
          });
        }
      }
      if (inputs.show_average_spacing && p?.statistics) {
        const text = ["high", "low"]
          .map(
            (k) =>
              (k === "high" ? "高点 " : "低点 ") +
              (p.statistics[k]?.display_integer ?? "—") +
              " 根",
          )
          .join("  ");
        ctx.font = "11px system-ui";
        ctx.textAlign = "left";
        ctx.fillStyle = "#8594a8";
        ctx.fillText(
          text,
          8,
          inputs.statistics_position === "bottom_left" ? h - 30 : 16,
        );
      }
    } else if (study.name === "BBANDS" || study.name === "SUPERTREND_PINE_V1") {
      const supertrend = study.name === "SUPERTREND_PINE_V1";
      for (let i = 0; i < rows.length; i++) {
        const row = rows[i],
          t = row.time / 1000;
        const px = x(t);
        if (px == null || px < 0 || px > w) continue;
        if (supertrend)
          for (const j of [5, 6, 7, 8]) {
            const price = row.values[j];
            if (price != null)
              render({
                shape: "text",
                points: [{ time: t, price }],
                text: j < 7 ? "●" : j === 7 ? "Buy" : "Sell",
                properties: { color: j % 2 ? "#4caf50" : "#ff5252" },
              });
          }
        const prev = rows[i - 1];
        if (!prev) continue;
        const px0 = x(prev.time / 1000);
        if (px0 == null) continue;
        for (const j of supertrend ? [3, 4] : [0]) {
          const values = [
            row.values[j],
            prev.values[j],
            prev.values[2],
            row.values[2],
          ];
          if (values.some((v) => v == null)) continue;
          ctx.fillStyle = supertrend
            ? j === 3
              ? "#4caf5024"
              : "#ff525224"
            : "#3797ef20";
          ctx.beginPath();
          values.forEach((v, k) =>
            ctx.lineTo(k === 0 || k === 3 ? px : px0, y(v!) || 0),
          );
          ctx.closePath();
          ctx.fill();
        }
      }
    }
  }
  ctx.restore();
}
