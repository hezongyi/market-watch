import { useState } from "react";
import { api } from "../../api";
import { Input } from "../components/ui/input";
import { Button } from "../components/ui/button";
import MobileSelect from "../MobileSelect";
import type { Spec, Step } from "./trading";
import type { Basis, ScaleIn } from "./ScaleInRules";

export type Policy = {
  version: "scale_v1";
  cancellation: true;
  once?: {
    timeframe: string;
    confirmation: string;
    ratio: string;
    unit: string;
    distance: string;
    catch_up: boolean;
  };
  daily?: string;
  repeat?: string;
  offset: string;
  fraction: string;
  spacing?: string;
  stop_at?: string;
  total_lots: string;
  ladder: string[];
  fixed_sl?: string;
  protect?: string[];
  flatten?: string[];
};
export type Limits = {
  account: string;
  version: string;
  spread: string;
  deviation: string;
  loss: string;
  risk: string;
  lots?: string;
};
const reversal = {
  timeframe: "H4",
  confirmation: "close",
  ratio: "0.5",
  unit: "r",
  distance: "1",
  catch_up: false,
};
export function preset(daily: boolean, holding: boolean): Policy {
  return {
    version: "scale_v1",
    cancellation: true,
    offset: "0.3",
    fraction: "0.5",
    total_lots: "",
    ladder: [],
    ...(daily
      ? { daily: "breakout" }
      : holding
        ? { repeat: "H4" }
        : { once: reversal }),
  };
}
export function scaleStep(
  alias: string,
  order: Basis,
  v: ScaleIn,
  limits: Omit<Limits, "account" | "risk">,
): Step {
  const p = v.policy!;
  const long = p.daily || p.repeat;
  const policy = {
    ...p,
    ladder: long ? p.ladder : [],
    spacing: long ? p.spacing : undefined,
    stop_at: long ? p.stop_at : undefined,
    fixed_sl: p.fixed_sl || undefined,
  };
  return {
    id: crypto.randomUUID(),
    module: "add",
    trigger: alias || undefined,
    requires_break_even: v.protection,
    condition: { kind: "scale_v1", source: "scale_v1", scale: policy },
    intent: {
      action: "open",
      symbol: order.symbol,
      order_type: order.order_type,
      rule_version: limits.version,
      entry_policy: "scale_v1",
      max_spread: limits.spread,
      max_deviation: limits.deviation,
      max_loss_usd: limits.loss,
    },
  };
}
export function bindScope(spec: Spec, v: ScaleIn) {
  const add = spec.steps.find((s) => s.condition?.scale);
  const p = add?.condition?.scale;
  if (!add || !p) return;
  const rules = spec.steps.filter((s) =>
    (s.targets?.length ? s.targets : [s.intent.position_step]).includes(
      add.trigger,
    ),
  );
  p.protect = v.coverStops
    ? rules
        .filter(
          (s) => s.module === "protection" && !s.after && s.intent.tp == null,
        )
        .map((s) => s.id)
    : [];
  p.flatten = v.coverAll
    ? rules
        .filter(
          (s) =>
            s.exit_window_seconds && s.intent.close_remaining && !s.portions,
        )
        .map((s) => s.id)
    : [];
  if ((v.coverStops && !p.protect.length) || (v.coverAll && !p.flatten.length))
    throw Error("请先添加对应的独立保护或 OMS 全平规则");
}
export const maxAdds = (v: ScaleIn) =>
  Number(
    v.maximum ||
      (v.policy?.daily || v.policy?.repeat ? v.policy.ladder.length : 0) +
        Number(!!v.policy?.once),
  );
function usd(value: string) {
  return value && Number.isFinite(Number(value))
    ? Number(value).toFixed(2)
    : "—";
}
type Result = {
  as_of: number;
  distance: string;
  assumed: boolean;
  reservation?: { lots: string; risk: string };
  current: {
    floating: string;
    risk: string;
    giveback: string;
    stopped: string;
  };
  pending_risk: string;
  available_risk: string;
  bid: string;
  ask: string;
  atr?: string;
  timeframe: string;
  bar_end?: number;
  replay?: {
    missing_at?: number;
    reason?: string;
    rows: {
      day: number;
      reason: string;
      index: number;
      target?: { price: string };
      possible_lots?: string[];
    }[];
  };
  daily_opens?: number[];
  add_deadline?: number;
  allocation: {
    spaces?: number;
    reachable: string;
    paths?: { count: number; lots: string; includes_once: boolean }[];
  };
  reason?: string;
  source_issue?: string;
  rows: {
    price: string;
    sl: string;
    lots: string;
    before: { giveback: string };
    after: { giveback: string; risk: string; after: string; stopped: string };
    remaining: string;
  }[];
};
export default function ScalePolicyEditor({
  v,
  order,
  update,
  limits,
  disabled,
}: {
  v: ScaleIn;
  order: Basis;
  update(p: Partial<ScaleIn>): void;
  limits?: Limits;
  disabled: boolean;
}) {
  const p = v.policy!;
  const [first, setFirst] = useState(""),
    [equal, setEqual] = useState("2"),
    [reduce, setReduce] = useState("0.02");
  const [count, setCount] = useState("5"),
    [distance, setDistance] = useState("30");
  const [replay, setReplay] = useState(false);
  const [atr, setAtr] = useState("");
  const [result, setResult] = useState<{
    key: string;
    data?: Result;
    message?: string;
  }>();
  const fx = ["EURUSD", "USDCAD"].includes(order.symbol);
  const unit = fx ? "pip" : "价差";
  const key = JSON.stringify([
    v,
    limits,
    order.ticket,
    order.open_price,
    atr,
    replay,
    distance,
  ]);
  const data = result?.key === key ? result.data : undefined;
  const patch = (part: Partial<Policy>) =>
    update({ policy: { ...p, ...part } });
  const once = p.once;
  const change = (part: Partial<typeof reversal>) =>
    patch({ once: { ...once!, ...part } });
  const field = (
    label: string,
    value: string | undefined,
    apply: (s: string) => void,
  ) => (
    <label>
      {label}
      <Input
        disabled={disabled}
        inputMode="decimal"
        value={value ?? ""}
        onChange={(e) => apply(e.target.value)}
      />
    </label>
  );
  const check = (
    label: string,
    active: boolean,
    apply: (b: boolean) => void,
  ) => (
    <label>
      <input
        type="checkbox"
        disabled={disabled}
        checked={active}
        onChange={(e) => apply(e.target.checked)}
      />
      {label}
    </label>
  );
  const frame = (label: string, value: string, apply: (s: string) => void) => (
    <MobileSelect
      label={label}
      disabled={disabled}
      value={value}
      items={["H1", "H4", "D1"].map((value) => ({ label: value, value }))}
      onChange={apply}
    />
  );
  async function estimate() {
    if (!limits) return;
    setResult({ key, message: "正在试算…" });
    try {
      const data = await api<Result>("/trading/scale/estimate", {
        account_id: limits.account,
        replay_days: replay && p.daily ? 8 : 0,
        add_deadline: p.daily
          ? (v.until ??
            (Number(v.deadline) > 0
              ? Date.now() + Number(v.deadline) * 3600000
              : undefined))
          : undefined,
        step: scaleStep("ref", order, v, limits),
        ...(order.ticket
          ? { ticket: order.ticket }
          : {
              entry: order.open_price,
              lots: limits.lots,
              sl: order.position?.initial_sl,
            }),
        max_adds: maxAdds(v),
        max_account_risk_usd: limits.risk,
        group_budget_usd: v.limit,
        atr_multiple: atr || undefined,
        distance: fx ? (Number(distance) / 10000).toFixed(8) : distance,
      });
      setResult({ key, data });
    } catch (e) {
      setResult({
        key,
        message:
          e instanceof Error ? e.message : "请核对参考价、行情与执行限额",
      });
    }
  }
  return (
    <fieldset
      disabled={disabled}
      style={{
        border: 0,
        padding: 0,
        minWidth: 0,
        display: "grid",
        gap: 12,
        margin: 0,
      }}
    >
      <strong>何时加</strong>
      {check("首仓后一次", !!once, (b) =>
        patch({ once: b ? reversal : undefined }),
      )}
      {once && (
        <>
          <div className="trading-field-pair">
            {frame("回撤周期", once.timeframe, (timeframe) =>
              change({ timeframe }),
            )}
            <MobileSelect
              label="确认方式"
              value={once.confirmation}
              onChange={(confirmation) =>
                change({ confirmation, catch_up: false })
              }
              items={[
                { label: "收盘确认 · 市价", value: "close" },
                { label: "盘中突破 · 挂单", value: "intrabar" },
              ]}
            />
            <MobileSelect
              label="启动依据"
              value={once.unit}
              onChange={(unit) => change({ unit, distance: "" })}
              items={[
                { value: "r", label: "首仓 R" },
                { value: "price", label: unit },
              ]}
            />
            {field(
              "启动距离",
              once.unit === "price" && fx && once.distance
                ? String(Number(once.distance) * 10000)
                : once.distance,
              (s) =>
                change({
                  distance:
                    once.unit === "price" && fx && s
                      ? (Number(s) / 10000).toFixed(8)
                      : s,
                }),
            )}
            {field("首仓比例 ×", once.ratio, (ratio) => change({ ratio }))}
          </div>
          {once.confirmation === "intrabar" &&
            check("越价允许补入", once.catch_up, (catch_up) =>
              change({ catch_up }),
            )}
        </>
      )}
      {check("每日挂单", !!p.daily, (b) =>
        patch({ daily: b ? "breakout" : undefined }),
      )}
      {p.daily && (
        <div className="trading-field-pair">
          <MobileSelect
            label="上一交易日"
            value={p.daily}
            items={[
              { value: "breakout", label: "破位 · Stop" },
              { value: "limit", label: "回撤 · Limit" },
            ]}
            onChange={(daily) => patch({ daily })}
          />
          {p.daily === "limit"
            ? field("实体回撤比例", p.fraction, (fraction) =>
                patch({ fraction }),
              )
            : field("偏移 × ATR14", p.offset, (offset) => patch({ offset }))}
        </div>
      )}
      {check("周期回撤反转", !!p.repeat, (b) =>
        patch({ repeat: b ? "H4" : undefined }),
      )}
      {p.repeat &&
        frame("收盘确认 · 市价", p.repeat, (repeat) => patch({ repeat }))}
      {p.daily && (once || p.repeat) && (
        <small>全组每日最多成交一次。挂单占用期间，其他信号会跳过。</small>
      )}
      {check("原仓已保本才加仓", v.protection, (protection) =>
        update({ protection }),
      )}
      {v.protection && <small>等待原仓保本，可在保护中设置。</small>}
      <strong>加多少</strong>
      {(p.daily || p.repeat) && (
        <>
          <details>
            <summary>生成递减档位</summary>
            <div className="trading-field-pair">
              {field("首档手数", first, setFirst)}
              {field("共几档", count, setCount)}
              {field("前几档等量", equal, setEqual)}
              {field("之后每档减少", reduce, setReduce)}
            </div>
            <Button
              type="button"
              variant="outline"
              disabled={
                !(
                  Number(first) > 0 &&
                  Number(count) > 0 &&
                  Number(count) <= 29 &&
                  Number(equal) >= 1 &&
                  Number(reduce) >= 0
                )
              }
              onClick={() =>
                patch({
                  ladder: Array.from({ length: Number(count) }, (_, i) =>
                    String(
                      +(
                        Number(first) -
                        Math.max(0, i + 1 - Number(equal)) * Number(reduce)
                      ).toFixed(8),
                    ),
                  ).filter((n) => Number(n) > 0),
                })
              }
            >
              生成档位
            </Button>
          </details>
          <label>
            逐档手数 · 逗号分隔
            <Input
              value={p.ladder.join(",")}
              onChange={(e) =>
                patch({ ladder: e.target.value.split(/[,， ]/u) })
              }
            />
          </label>
        </>
      )}
      <div className="trading-field-pair">
        {field("累计手数上限", p.total_lots, (total_lots) =>
          patch({ total_lots }),
        )}
        {field("最多次数", v.maximum ?? String(maxAdds(v)), (maximum) =>
          update({ maximum }),
        )}
        {field("组风险上限 USD", v.limit, (limit) => update({ limit }))}
        {field("固定止损（可选）", p.fixed_sl, (fixed_sl) =>
          patch({ fixed_sl }),
        )}
      </div>
      <small>
        默认在参考柱外 0.3 ATR14 设置止损。确认后市价执行限 5 分钟，追入不超过
        0.3 ATR。
      </small>
      <strong>何时停</strong>
      <div className="trading-field-pair">
        {(p.daily || p.repeat) && (
          <>
            {field(
              "最小间距 " + unit,
              fx && p.spacing ? String(Number(p.spacing) * 10000) : p.spacing,
              (s) =>
                patch({
                  spacing: fx && s ? (Number(s) / 10000).toFixed(8) : s,
                }),
            )}
            {field("停止加仓价", p.stop_at, (stop_at) => patch({ stop_at }))}
          </>
        )}
        {field("有效小时", v.deadline, (deadline) => update({ deadline }))}
      </div>
      <small>
        不超过管理截止。授权 OMS
        撤换本规则挂单。新仓默认仅带初始止损，分批名单保持不变。
      </small>
      {check("纳入原仓独立保护", !!v.coverStops, (coverStops) =>
        update({ coverStops }),
      )}
      {check("纳入 OMS 全平", !!v.coverAll, (coverAll) => update({ coverAll }))}
      {limits && (
        <>
          {p.daily && check("同时回放最近 8 个交易日", replay, setReplay)}
          <MobileSelect
            label="回撤情景"
            value={atr || "custom"}
            onChange={(s) => setAtr(s === "custom" ? "" : s)}
            items={[
              { label: "自定距离", value: "custom" },
              { label: "0.5 ATR", value: "0.5" },
              { label: "1 ATR", value: "1" },
            ]}
          />
          <div className="trading-field-pair">
            {!atr && field("反向 " + unit, distance, setDistance)}
            <Button type="button" variant="outline" onClick={estimate}>
              风险试算
            </Button>
          </div>
          {result?.key === key && result.message && (
            <small>{result.message}</small>
          )}
          {data && <ScaleReport data={data} order={order} p={p} />}
        </>
      )}
    </fieldset>
  );
}

function reason(code: string) {
  const labels: Record<string, string> = {
    NO_MORE_SESSIONS: "已到加仓期限内最后一个交易日",
    ORDER_UNKNOWN: "顺序或报价侧未知",
    ASSUMED_FILL: "假设成交",
    ASSUMED_FILL_SL: "分钟线复核 · 假设成交后止损",
    NOT_TOUCHED: "未触价",
    SCALE_LIMIT: "到达停止边界",
    SCALE_GAP: "间距不足",
    ADD_LIMIT: "累计额度不足",
    EMPTY_BODY: "上一日无实体",
    ANALYSIS_INPUT_PENDING: "等待确认行情",
    RISK_LIMIT: "超出单笔风险",
    GROUP_RISK_LIMIT: "超出可用风险额度",
    PRIOR_STOP: "原仓先触及止损",
    GROUP_RESERVED: "原单仍在核对",
    SOURCE_BINDING_CHANGED: "请核对自建行情绑定",
  };
  return labels[code] ?? code;
}

function ScaleReport({
  data,
  order,
  p,
}: {
  data: Result;
  order: Pick<Step["intent"], "symbol" | "order_type">;
  p: Policy;
}) {
  return (
    <div aria-live="polite">
      <small>
        {data.assumed ? "假设首仓" : "已核实持仓"} ·{" "}
        {new Date(data.as_of).toLocaleString()} · 反向价差 {data.distance}
      </small>
      {data.reservation && (
        <p>
          预占 {data.reservation.lots} 手 · {usd(data.reservation.risk)} USD
        </p>
      )}
      <strong>按手数与间距最多可加 {data.allocation.reachable} 手</strong>
      <p>
        {order.symbol} · {order.order_type === "buy" ? "多" : "空"} · {data.bid}{" "}
        / {data.ask}
        <br />
        当前浮盈 {usd(data.current.floating)} · 全部触损{" "}
        {usd(data.current.stopped)} USD
        <br />
        持仓风险 {usd(data.current.risk)} · 挂单 {usd(data.pending_risk)} · 可用{" "}
        {usd(data.available_risk)} USD
      </p>
      {data.daily_opens && data.add_deadline && (
        <p>
          {data.daily_opens.length
            ? "首次可挂 " + new Date(data.daily_opens[0]).toLocaleString()
            : "期限内没有新的交易日"}
          <br />
          加仓截止 {new Date(data.add_deadline).toLocaleString()}
        </p>
      )}
      {data.allocation.paths?.map((path) => (
        <small key={String(path.includes_once)}>
          {p.once
            ? path.includes_once
              ? "含首仓比例单"
              : "不含首仓比例单"
            : "长期档位"}
          {" · "}
          {path.count} 次 · {path.lots} 手<br />
        </small>
      ))}
      {data.atr && data.bar_end && (
        <small>
          {data.timeframe} ATR14 {Number(data.atr).toPrecision(5)} ·{" "}
          {new Date(data.bar_end).toLocaleString()}
        </small>
      )}
      <p>以下按逐档成交后回撤试算，未来档位按最小间距推演。</p>
      {data.rows.map((r, i) => (
        <p key={i}>
          {i + 1} · {r.lots} 手 @ {r.price} · SL {r.sl}
          <br />
          回吐 {usd(r.before.giveback)} → {usd(r.after.giveback)} USD
          <br />
          止损风险 {usd(r.after.risk)} · 可用 {usd(r.remaining)} USD
          <br />
          回撤后 {usd(r.after.after)} · 全部触损 {usd(r.after.stopped)} USD
        </p>
      ))}
      {data.replay && (
        <details>
          <summary>逐日回放 · 假设成交</summary>
          <small>按已确认日线估算，必要时复核分钟线。报价侧或顺序不明时停止推演。</small>
          {data.replay.rows.map((r) => (
            <p key={r.day}>
              {new Date(r.day).toLocaleDateString()} · 第 {r.index} 档 ·{" "}
              {r.target?.price} · {reason(r.reason)}{" "}
              {r.possible_lots?.join(" 或 ")}
            </p>
          ))}
          {data.replay.missing_at && (
            <p>
              缺少完整参考柱 ·{" "}
              {new Date(data.replay.missing_at).toLocaleString()}
            </p>
          )}
          {data.replay.reason && reason(data.replay.reason)}
        </details>
      )}
      {(data.reason || data.source_issue) && (
        <small>试算停止 · {reason(data.reason || data.source_issue!)}</small>
      )}
    </div>
  );
}

export function ScaleReview({
  accountId,
  spec,
  step,
  ticket,
}: {
  accountId: string;
  spec: Spec;
  step: Step;
  ticket?: string;
}) {
  const [result, setResult] = useState<{
    key: string;
    data?: Result;
    message?: string;
  }>();
  const policy = step.condition?.scale;
  const entry = spec.steps.find(
    (s) => s.id === step.trigger && s.module === "entry",
  )?.intent;
  const key = JSON.stringify([accountId, spec, step.id, ticket]);
  const current = result?.key === key ? result : undefined;
  if (!policy) return null;
  if (!ticket && !(entry?.price && entry.sl && entry.lots))
    return <small>核实首仓价格、手数和止损后可试算。</small>;
  async function estimate(mode: string) {
    setResult({ key, message: "正在试算…" });
    try {
      const data = await api<Result>("/trading/scale/estimate", {
        account_id: accountId,
        step,
        mode,
        ...(ticket
          ? { ticket }
          : { entry: entry?.price, sl: entry?.sl, lots: entry?.lots }),
        max_adds: spec.max_adds,
        group_budget_usd: spec.group_budget_usd,
        max_account_risk_usd: spec.max_account_risk_usd,
        add_deadline: spec.add_deadline,
        distance: "1",
        atr_multiple: "1",
        replay_days: mode === "daily" ? 8 : 0,
      });
      setResult({ key, data });
    } catch {
      setResult({ key, message: "行情或持仓暂未核实，请稍后再试。" });
    }
  }
  return (
    <section className="trading-summary">
      <strong>加仓风险 · 回撤 1 ATR14</strong>
      <div className="trading-field-pair">
        {(
          [
            ["once", "首仓回撤"],
            ["daily", "每日挂单"],
            ["repeat", "周期反转"],
          ] as const
        ).map(
          ([mode, label]) =>
            policy[mode] && (
              <Button
                key={mode}
                type="button"
                variant="outline"
                disabled={current?.message === "正在试算…"}
                onClick={() => void estimate(mode)}
              >
                {label}试算
              </Button>
            ),
        )}
      </div>
      {current?.message && <small role="status">{current.message}</small>}
      {current?.data && (
        <ScaleReport data={current.data} order={step.intent} p={policy} />
      )}
    </section>
  );
}
