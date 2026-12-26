import { anchorMatches } from "../trading/chartData";
import type { PlanBar } from "../trading/PlanCandleChart";
import type { ExitLinePoint } from "../trading/trading";
import { chartSymbolKey } from "../chartIdentity";
import { seriesIdentity } from "../market";
export const resolutions: Record<string, string> = {
  M1: "1",
  M5: "5",
  M15: "15",
  M30: "30",
  H1: "60",
  H4: "240",
  D1: "1D",
  W1: "1W",
  MN: "1M",
};
export const frameOf = (r?: string) =>
  Object.keys(resolutions).find((k) => resolutions[k] === r || k === r);
export type Bar = PlanBar & {
  chart_time?: number;
  volume?: string | number | null;
  composite_revision_id?: string;
};
export type Source = {
  series_kind: string;
  instrument: string;
  timeframe: string;
};
export function source(symbol: string, timeframe: string): Source {
  return { ...seriesIdentity(chartSymbolKey(symbol)), timeframe };
}
export type Meta = {
  display_symbol?: string;
  symbol: string;
  frames: string[];
  name?: string;
  precision?: number;
  source: string;
  source_display?: string;
  series_kind: string;
  calendar?: string;
  volume_kind?: string;
  volume_unit?: string;
  created?: boolean;
  composite_id?: string;
  realtime_enabled?: boolean;
};
export type Page = {
  volume_kind?: string;
  volume_unit?: string;
  bars: Bar[];
  timeframe?: string;
  series_kind?: string;
  revision_id?: string;
  history_version_id?: string;
  input_revision?: number;
  as_of?: number;
  composite_id?: string;
  calendar?: string;
  basis?: string;
  precision?: number;
  symbol?: string;
  source?: string;
  display_snapshot_id?: string;
  provider_snapshot_id?: string;
  dependency_before?: number;
  dependency_revision?: string;
  mobile_cached?: boolean;
  pending?: unknown[];
  has_more?: boolean;
  next_before?: number;
  history_check?: { next_revision?: unknown; next_tail_revision?: unknown };
  provider_acceptance?: { start: number }[];
};
export type Values = Record<string, string | boolean | number>;
export type Study = {
  id: string;
  version?: string;
  name: string;
  params: Values;
  inputs: Values;
  hidden?: boolean;
  collapsed?: boolean;
};
export type InputRule = {
  id: string;
  name?: string;
  label?: string;
  type: string;
  default: string | boolean | number;
  options?: string[];
  min?: number;
  max?: number;
  group?: string;
  max_length?: number;
};
export type Definition = {
  label: string;
  aliases?: string[];
  pane: string;
  series: { key: string; type: string; label?: string }[];
  levels?: number[];
  params: Values;
  parameter_schema: Record<string, InputRule>;
  display_inputs?: InputRule[] | Values;
  render_profile?: string;
  version: string;
};
export type Catalog = Record<string, Definition>;
export type Layout = {
  frame: string;
  favorites: string[];
  studies: Study[];
  volume: boolean;
};
export const defaults: Layout = {
  frame: "H4",
  favorites: ["H1", "H4", "D1"],
  studies: [],
  volume: false,
};
export type Drawing = {
  id: string;
  points: ExitLinePoint[];
  binding: string;
  original: string[];
};
export const barTime = (b: Bar) => b.chart_time ?? b.start;
export const binding = (page: Page) =>
  JSON.stringify([
    page.composite_id,
    page.revision_id,
    page.history_version_id,
    page.calendar,
    page.basis,
  ]);
export const stamp = (b: Bar) =>
  JSON.stringify([b.start, b.end, b.open, b.high, b.low, b.close]);
export function validDrawing(d: Drawing, page: Page) {
  return (
    d.binding === binding(page) &&
    d.points.every((pt, i) => {
      const row = page.bars.find((b) => b.start === pt.start);
      return (
        row &&
        anchorMatches(row, pt) &&
        !row.session_conflict &&
        stamp(row) === d.original[i] &&
        (!i || pt.start > d.points[i - 1].start)
      );
    })
  );
}
export function checkedBars(rows: Bar[]) {
  let prior = -Infinity,
    priorStart = -Infinity;
  for (const row of rows) {
    const time = barTime(row),
      values = [row.open, row.high, row.low, row.close];
    if (
      !Number.isSafeInteger(time) ||
      time % 1000 ||
      time <= prior ||
      !Number.isSafeInteger(row.start) ||
      row.start <= priorStart ||
      !Number.isSafeInteger(row.end) ||
      row.end <= row.start ||
      values.some(
        (v) =>
          v == null ||
          v === "" ||
          !Number.isFinite(+v) ||
          +v < +row.low ||
          +v > +row.high,
      )
    )
      throw Error("行情时间或价格异常，请重新读取");
    prior = time;
    priorStart = row.start;
  }
  return rows;
}
export function checkPage(q: Source, p: Page, previous?: Page) {
  if (
    !p?.bars ||
    (p.timeframe && p.timeframe !== q.timeframe) ||
    (p.series_kind && p.series_kind !== q.series_kind) ||
    (q.series_kind === "composite" &&
      p.composite_id &&
      p.composite_id !== q.instrument) ||
    (q.series_kind === "history" &&
      p.history_version_id &&
      p.history_version_id !== q.instrument) ||
    (previous &&
      (
        [
          "revision_id",
          "history_version_id",
          "input_revision",
          "calendar",
          "basis",
        ] as const
      ).some(
        (k) => p[k] != null && previous[k] != null && p[k] !== previous[k],
      ))
  )
    throw Error("行情版本已变化，请刷新图表");
  if (
    q.series_kind === "composite" &&
    p.revision_id &&
    p.bars.some(
      (b) =>
        b.composite_revision_id && b.composite_revision_id !== p.revision_id,
    )
  )
    throw Error("K 线版本不一致");
  checkedBars(p.bars);
}
export function mergeBars(old: Bar[], rows: Bar[], prepend = false) {
  const map = new Map<number, Bar>();
  for (const row of prepend ? [...rows, ...old] : [...old, ...rows])
    map.set(row.start, row);
  return checkedBars([...map.values()].sort((a, b) => a.start - b.start));
}
export function anchored(rows: Bar[], time: number) {
  return rows.findIndex((b) => time >= b.start && time < b.end);
}
export function displayFields(meta: Definition): InputRule[] {
  const obj = meta.display_inputs;
  return Array.isArray(obj)
    ? obj
    : Object.entries(obj || {}).map(([id, value]) => ({
        id,
        default: value,
        type: "bool",
        label: id === "showsignals" ? "显示信号" : "高亮趋势",
      }));
}
export function createStudy(name: string, meta: Definition): Study {
  return {
    id: crypto.randomUUID(),
    version: meta.version,
    name,
    params: { ...meta.params },
    inputs: Object.fromEntries(
      displayFields(meta).map((d) => [d.id, d.default]),
    ),
  };
}
