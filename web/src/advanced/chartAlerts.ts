export type IndicatorSpec = {
  name: "SMA" | "EMA" | "RSI" | "MACD" | "ROLLING_RANGE_SQUEEZE" | "PAIO_V1";
  version: "1";
  params: Record<string, number | boolean | string>;
  output: string;
};
export type LineGeometry = {
  kind: "horizontal_line" | "horizontal_ray" | "trend_line" | "ray";
  points: { time: number; index: number; price: string }[];
  scale: "linear" | "log";
  extend_left: boolean;
  extend_right: boolean;
  mapping_version: "bar-index-v1";
};
export type Operand = {
  kind: "price" | "constant" | "indicator" | "line";
  value?: string | null;
  indicator?: IndicatorSpec | null;
  line?: LineGeometry | null;
};
export type Condition = {
  relation: string;
  left: Operand;
  right?: Operand | null;
  lower?: string | null;
  upper?: string | null;
  offset?: {
    kind: "atr";
    version: "1";
    timeframe: string;
    period: number;
    multiplier: string;
    reference: "closed_at_evaluation_bar_open";
  } | null;
};
export type Association = {
  workspace_id: string;
  chart_id: string;
  generation: string;
  object_id: string | null;
  object_kind: "drawing" | "indicator" | null;
  native_object_id?: string | null;
  chart_index?: number | null;
};
export type AssistantReview = {
  focus: string;
  plan_id: string | null;
  plan_version: number | null;
};
export const newAssistantReview = (): AssistantReview => ({focus: "", plan_id: null, plan_version: null});
export type AlertConfig = {
  assistant_review?: AssistantReview | null;
  name: string;
  instrument: string;
  series_kind: "managed" | "provider" | "composite";
  source: string;
  timeframe: string;
  mode: "close" | "intrabar";
  condition: Condition;
  max_triggers: 1 | 2 | 3;
  expires_at: number | null;
  close_expiry_grace_ms?: 0 | 120000;
  message: string;
  notify_web: boolean;
  notify_ntfy: boolean;
  late_delivery: "log_only" | "notify";
  association: Association | null;
  calculation_version: "chart-python-v1";
  calculation_origin?: number | null;
  published?: boolean;
  composite_revision_id?: string | null;
  seam_policy?: "reject" | "accept_raw";
};
export type DisplayIdentity = { code: string; series_kind: string; source: string; basis?: string | null; timeframe: string };
export type PreviousDayPreset = {
  kind: "previous_day";
  lower: string;
  upper: string;
  reference_date: string;
  reference_start: number;
  reference_end: number;
  day_end: number;
  expires_at: number;
  calendar: string;
  outside: boolean;
  composite_revision_id: string;
  phone_available: boolean;
};
export type AlertContext = {
  previous_day?: PreviousDayPreset;
  display_identity?: DisplayIdentity;
  request_id: string;
  instrument: string;
  series_kind: "managed" | "provider" | "composite";
  timeframe: string;
  price?: string;
  quick_create?: boolean;
  phone_available?: boolean;
  display_name?: string;
  display_source?: string;
  display_label?: string;
  price_presentation?: {text: string; value: string};
  source?: string;
  association: Association;
  line?: LineGeometry;
  indicator?: IndicatorSpec;
  calculation_origin?: number | null;
  published?: boolean;
  composite_revision_id?: string | null;
};
export type AlertRow = {
  market_identity?: Record<string, unknown>;
  display_identity?: DisplayIdentity;
  last_triggered_at?: number | null;
  last_notification?: {
    event_id: string;
    notification_id: string;
    status: string;
    outbox_status: string;
    ack_at?: number | null;
  } | null;
  display_label?: string;
  id: string;
  name: string;
  version: number;
  control_revision: number;
  run: number;
  status: string;
  health: string;
  health_reason: string | null;
  count: number;
  max_triggers: number;
  effective_at: number;
  created_at: number;
  updated_at: number;
  config: AlertConfig;
  condition_summary: string;
  runtime: Record<string, unknown>;
  activity?: {
    taken_over_at?: number | null;
    last_checked_at?: number | null;
    last_evaluated_at?: number | null;
    last_input_at?: number | null;
    last_outcome?: string | null;
  };
  execution?: {
    settlement_pending?: boolean;
    state: string;
    label: string;
    message?: string | null;
    reason_code?: string | null;
    taken_over_at?: number | null;
    last_checked_at?: number | null;
    last_evaluated_at?: number | null;
    last_outcome?: string | null;
    last_input_at?: number | null;
    last_gap?: { start?: number | null; end?: number | null; bounds: string; unrecoverable?: boolean; resolved_at?: number };
    notification?: { status: string; outbox_status?: string; message?: string; device_received?: boolean };
    phone_configuration?: { reason_code?: string | null; message?: string | null };
  } | null;
};
export function isFixedPrice(config: AlertConfig) {
  const c = config.condition;
  return config.series_kind === "composite" && c.left.kind === "price" && !c.offset &&
    (["enter", "exit", "break_upper", "break_lower"].includes(c.relation) ||
      c.right?.kind === "constant" || c.right?.line?.kind === "horizontal_line");
}
/** Price-axis alerts follow the full series identity, independently of layout. */
export function isChartPrice(config: AlertConfig) {
  const c = config.condition;
  return !config.association?.object_kind && !c.offset && c.left.kind === "price" &&
    c.right?.kind === "constant" && ["cross", "cross_up", "cross_down", "above", "below"].includes(c.relation);
}
export function isChartRange(config: AlertConfig) {
  const c = config.condition;
  return config.series_kind === "composite" && !config.association?.object_kind && c.left.kind === "price" && !c.offset &&
    c.relation === "exit" && [c.lower, c.upper].every(v => typeof v === "string" &&
      Number.isFinite(Number(v)) && Number(v) > 0) && Number(c.lower) < Number(c.upper);
}
export function offsetSnapshot(value: unknown): string | null {
  if (!value || typeof value !== "object") return null;
  const v = value as Record<string, unknown>;
  return [v.base_target, v.atr, v.signed_offset, v.threshold].every(x => typeof x === "string")
    ? `原目标 ${v.base_target} · ATR ${v.atr} · 偏移 ${v.signed_offset} · 实际边界 ${v.threshold}` : null;
}
export const reviewLabels = {pending: "等待复核", running: "复核中", completed: "已复核",
  uncertain: "待核对", failed: "复核失败", expired: "已过期"} as const;
export type AlertEvent = {
  assistant_review?: {status: keyof typeof reviewLabels; session_id: string | null; summary: string | null} | null;
  device_received_at?: number | null;
  delivery_attempts?: number;
  next_delivery_at?: number | null;
  display_identity?: DisplayIdentity;
  notice?: { id: string; first_seq: number; viewed_at: number | null; handled_at: number | null } | null;
  display_label?: string;
  id: string;
  alert_id: string;
  occurred_at: number;
  detected_at: number;
  direction: string;
  price: string;
  threshold: string;
  evidence: {
    rule_version: number;
    alert_created_at?: number;
    ordinal: number;
    left: string;
    late: boolean;
    config: AlertConfig;
    observation: Record<string, unknown>;
  };
  message: string;
  notification_id: string;
  notification_status: string;
  ack_at: number | null;
  delivery_status: string;
};
export type Capabilities = {
  composite_revision_id?: string | null;
  phone?: {available: boolean; reason: string | null};
  sources: {
    source: string;
    series_kind: "managed" | "provider" | "composite";
    basis: string;
    available: boolean;
    reason: string | null;
    observation_basis: string;
    atr_frames?: string[];
    price_modes?: Record<AlertConfig["mode"], { available: boolean; reason: string | null }>;
  }[];
  modes: string[];
  indicators: string[];
  indicator_metadata?: Record<
    string,
    {
      label: string;
      params: Record<string, number | boolean | string>;
      parameter_schema: Record<
        string,
        {
          label?: string;
          group?: string;
          min?: number;
          max?: number;
          max_length?: number;
          options?: string[];
          type: string;
        }
      >;
      series: { key: string; label?: string; type: string }[];
    }
  >;
  line_mapping: string;
};
export const statuses: Record<string, string> = {
  active: "监控中",
  paused: "已暂停",
  completed: "已完成",
  expired: "已到期",
  archived: "已删除",
};
export const healthNames: Record<string, string> = {
  warming: "等待数据 / 预热",
  ready: "数据就绪",
  stale: "数据陈旧 / 缺口",
  coverage_pending: "判定依赖待核实",
  blocked: "等待处理",
  error: "判定失败",
};
export const relations: Record<string, string> = {
  cross: "穿过",
  cross_up: "上穿",
  cross_down: "下穿",
  above: "高于",
  below: "低于",
  enter: "进入价格区间",
  exit: "离开价格区间",
  break_upper: "上破区间上沿",
  break_lower: "下破区间下沿",
};
export const deliveryNames: Record<string, string> = {
  accepted: "推送服务已接受",
  quiet: "静默时段，稍后投递",
  web_only: "仅网页",
  pending: "等待投递",
  sending: "正在投递",
  server_accepted: "推送服务已接受",
  acknowledged: "已确认",
  suppressed: "迟到，仅记录",
  late_suppressed: "迟到，仅记录",
  delivery_error: "投递失败",
  blocked: "投递受阻",
  cancelled: "已停止此事件投递",
};
export const indicatorDefaults: Record<string, Record<string, number | boolean | string>> = {
  SMA: { period: 20 },
  EMA: { period: 20 },
  RSI: { period: 14 },
  MACD: { fast: 12, slow: 26, signal: 9 },
  PAIO_V1: {},
  ROLLING_RANGE_SQUEEZE: { k: 10, lookback: 252, low_pct: 5, confirm_on_close: true },
};

export function indicatorUnit(value: IndicatorSpec): string {
  if (value.name === "PAIO_V1") return "boolean";
  if (value.name === "ROLLING_RANGE_SQUEEZE")
    return ({sma:"price", signal:"boolean", pct_rank:"percent"} as Record<string,string>)[value.output] || "ratio";
  return value.name === "RSI" ? "RSI" : value.name === "MACD" ? "MACD" : "price";
}
export function validAlertContext(
  value: unknown,
  workspace: string | undefined,
): value is AlertContext {
  if (
    !value ||
    typeof value !== "object" ||
    JSON.stringify(value).length > 12_000
  )
    return false;
  const v = value as AlertContext,
    a = v.association;
  return (
    typeof v.request_id === "string" &&
    (v.quick_create === undefined || typeof v.quick_create === "boolean") &&
    v.request_id.length <= 100 &&
    typeof v.instrument === "string" &&
    (v.series_kind === "composite" ? /^[a-f0-9]{64}$/.test(v.instrument) : /^[A-Za-z0-9:_-]{1,40}$/.test(v.instrument)) &&
    ["managed", "provider", "composite"].includes(v.series_kind) &&
    ["M1", "M5", "M15", "M30", "H1", "H4", "D1", "W1", "MN"].includes(
      v.timeframe,
    ) &&
    (v.display_identity === undefined ||
      (!!v.display_identity && typeof v.display_identity === "object" &&
        typeof v.display_identity.code === "string" && v.display_identity.code.length > 0 && v.display_identity.code.length <= 128 &&
        v.display_identity.series_kind === v.series_kind && v.display_identity.timeframe === v.timeframe &&
        typeof v.display_identity.source === "string" && v.display_identity.source.length <= 100)) &&
    !!a &&
    a.workspace_id === workspace &&
    [a.chart_id, a.generation].every(
      (s) => typeof s === "string" && s.length > 0 && s.length <= 100,
    ) &&
    (v.price === undefined ||
      (typeof v.price === "string" &&
        Number.isFinite(Number(v.price)) &&
        Number(v.price) > 0))
  );
}
export function freshDraft(context: AlertContext): AlertConfig {
  const paio = context.indicator?.name === "PAIO_V1";
  const squeeze = context.indicator?.name === "ROLLING_RANGE_SQUEEZE" && context.indicator.output === "signal";
  const price = !context.line && !context.indicator;
  const preset = context.previous_day;
  return {
    name: preset ? `${context.display_identity?.code || context.display_name || ""} 前日高低突破`.trim().slice(0,100) : squeeze ? "Rolling Range Squeeze" : context.display_identity?.code && !context.line && !context.indicator
      ? `${context.display_identity.code} ${relations.cross} ${context.price_presentation?.text || context.price || ""}`
      : (context.display_label || context.instrument) + " 告警",
    instrument: context.instrument,
    series_kind: context.series_kind,
    source: context.source || "",
    timeframe: preset ? "M5" : context.timeframe,
    mode: preset ? "close" : price ? "intrabar" : "close",
    condition: preset ? {relation:"exit", left:{kind:"price"}, lower:preset.lower, upper:preset.upper} : {
      relation: squeeze || paio ? "above" : price ? "cross" : "cross_up",
      left: context.indicator
        ? { kind: "indicator", indicator: context.indicator }
        : { kind: "price" },
      right: context.line
        ? { kind: "line", line: context.line }
        : { kind: "constant", value: squeeze || paio ? "0" : context.price || "" },
    },
    max_triggers: 1,
    expires_at: preset?.expires_at ?? null,
    ...(preset ? {close_expiry_grace_ms:120000 as const} : {}),
    message: preset ? `前日高低突破 · 参考交易日 ${preset.reference_date}` : squeeze ? "Rolling Range Squeeze triggered" : "",
    notify_web: true,
    notify_ntfy: price && context.phone_available === true,
    late_delivery: "log_only",
    association: price ? null : context.association,
    calculation_version: "chart-python-v1",
    calculation_origin: context.calculation_origin ?? null,
    published: context.published ?? false,
    ...(context.series_kind === "composite" ? {composite_revision_id:preset?.composite_revision_id ?? context.composite_revision_id ?? null,
      seam_policy:"reject" as const} : {}),
  };
}

/** A relation owns one mutually exclusive payload, including restored drafts. */
export function normalizeCondition(value: Condition, relation = value.relation): Condition {
  if (["enter", "exit", "break_upper", "break_lower"].includes(relation))
    return { relation, left: { kind: "price" }, lower: value.lower ?? "", upper: value.upper ?? "" };
  const left = value.left;
  const unit = (operand: Operand) => operand.kind === "constant" ? "constant" :
    operand.indicator ? indicatorUnit(operand.indicator) : "price";
  let right = value.right ?? { kind: "constant" as const, value: "" };
  if (unit(right) !== "constant" && unit(left) !== unit(right)) right = { kind: "constant", value: "" };
  const offset = value.offset && ["cross_up", "cross_down", "above", "below"].includes(relation) &&
    unit(left) === "price" && ["constant", "line", "indicator"].includes(right.kind) &&
    ["price", "constant"].includes(unit(right)) ? value.offset : undefined;
  return { relation, left, right, ...(offset ? { offset } : {}) };
}

/** Historical presentation is derived solely from the event's frozen config. */
export function eventPresentation(event: AlertEvent) {
  const config = event.evidence?.config;
  const operand = (value?: Operand | null) => value?.kind === "indicator" ?
    `${value.indicator?.name ?? "指标"} ${value.indicator?.output ?? ""}` :
    value?.kind === "constant" ? value.value ?? "" : value?.kind === "line" ? "画线" : "价格";
  const c = config?.condition;
  const edge = c?.relation === "exit" ? (Number(event.evidence.left) > Number(c.upper) ? " · 上破上沿" : Number(event.evidence.left) < Number(c.lower) ? " · 下破下沿" : "") : "";
  const summary = c ? `${operand(c.left)} ${relations[c.relation] ?? c.relation} ${
    ["enter", "exit", "break_upper", "break_lower"].includes(c.relation) ? `${c.lower ?? ""}–${c.upper ?? ""}` : operand(c.right)}${edge}` : "";
  const name = config?.name ?? "";
  return { name, summary, search: [name, summary, config?.instrument, event.display_label, event.message].filter(Boolean).join(" ").toLocaleLowerCase() };
}
