import {price} from "./format";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { displayTime } from "../displayTime";
import { splitLots, validParts } from "./lotAllocation";
import type { EntryProgress } from "./trading";
import "./order-parts.css";

export function OrderParts({
  value,
  change,
  disabled,
  total,
  rule,
  manual = false,
}: {
  value: string;
  change: (v: string) => void;
  disabled: boolean;
  total?: string;
  rule?: Parameters<typeof splitLots>[2];
  manual?: boolean;
}) {
  const parts = total && rule ? splitLots(total, value, rule) : [];
  return (
    <div className="oms-parts">
      <div role="group" aria-label="下单份数">
        <span>下单份数</span>
        <Button
          type="button"
          variant="outline"
          aria-label="减少下单份数"
          disabled={disabled || +value <= 1}
          onClick={() => change(String(Math.min(10, +value - 1)))}
        >
          −
        </Button>
        <Input
          aria-label="下单份数"
          inputMode="numeric"
          maxLength={2}
          disabled={disabled}
          value={value}
          onChange={(e) => {
            if (/^\d{0,2}$/.test(e.target.value)) change(e.target.value);
          }}
        />
        <Button
          type="button"
          variant="outline"
          aria-label="增加下单份数"
          disabled={disabled || +value >= 10}
          onClick={() => change(String(+value + 1))}
        >
          ＋
        </Button>
      </div>
      <small aria-live="polite">
        {!validParts(value) ? (
          "请输入 1–10 份"
        ) : !total || !rule ? (
          "按可用总量拆分，每票带止损"
        ) : parts.length ? (
          <>
            {total} 手 · {parts.join(" + ")}
            {parts.length < +value &&
              " · 受每票最小手数限制，实际 " + parts.length + " 份"}
          </>
        ) : (
          "总手数不符合最小量、步长或单票上限"
        )}
      </small>
      {manual && +value > 1 && (
        <small>
          各份可能成交价不同。遇拒绝或结果不明时停止后续下单，不补发。
        </small>
      )}
    </div>
  );
}

const states: Record<string, string> = {
  active: "在途",
  pending: "已挂",
  position: "持仓",
  filled: "已成交",
  closed: "已平仓",
  cancelled: "已撤",
  rejected: "已拒绝",
  unsent: "未派发",
  unknown: "结果待核对",
  accepted: "已登记",
  dispatched: "已派发",
  executing: "执行中",
  expired: "已过期",
  skipped: "已跳过",
  stopped: "已停止",
};
export function OrderProgress({
  progress: p,
  offline = false,
}: {
  progress: EntryProgress;
  offline?: boolean;
}) {
  const remaining = Number(p.pending) > 0;
  return (
    <section className="oms-parts" aria-label="逐票进度">
      <strong>
        {offline ? "上次核实 · " : ""}目标 {price(p.planned)} 手 · 已成 {price(p.filled)} 手
      </strong>
      <span>
        已挂 {price(p.pending)} 手
        {remaining &&
          "（" +
            p.orders.filter((o) => o.status === "pending").length +
            "/" +
            p.parts +
            " 票）"}{" "}
        · 未派发 {price(p.unsent)} 手
        {p.position != null && " · 持仓 " + price(p.position) + " 手"}
        {Number(p.active) > 0 && " · 在途 " + price(p.active) + " 手"}
        {Number(p.rejected) > 0 && " · 拒绝 " + price(p.rejected) + " 手"}
        {p.cancelled != null && " · 已撤 " + price(p.cancelled) + " 手"}
        {p.unknown != null && " · 未决 " + price(p.unknown) + " 手"}
      </span>
      {p.triggered && remaining && (
        <strong role="status">
          {p.position != null && Number(p.position) === 0
            ? "持仓已平，仍有挂单"
            : "余单仍可能成交"}
          ，不追发
        </strong>
      )}
      {p.verified_at && (
        <small>最后核实 {displayTime(p.verified_at, true)}</small>
      )}
      <details>
        <summary>逐票核对 · {p.parts} 份</summary>
        {p.orders.map((o) => (
          <p key={o.index}>
            第 {o.index} 份 · {o.lots} 手 · {states[o.status] ?? o.status}
            {o.ticket && " #" + o.ticket}
            {o.price && " · 价格 " + o.price}
            {o.sl && " · SL " + o.sl}
            {o.tp && " · TP " + o.tp}
            {o.reason && " · " + o.reason}
          </p>
        ))}
      </details>
    </section>
  );
}
