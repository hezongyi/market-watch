import { ScaleBasis, scaleUnit } from "./scaleDisplay";
import { scaleReason } from "./ScalePolicyEditor";
import { price } from "./format";
import type { Plan, Step } from "./trading";
export function ScaleSummary({ step }: { step?: Step }) {
  const p = step?.condition?.scale;
  if (!p || !step) return null;
  const { unit, display } = scaleUnit(step.intent.symbol);
  return (
    <div className="trading-summary">
      <strong>
        {step.intent.symbol} · {step.intent.order_type === "sell" ? "空" : "多"}{" "}
        · 累计上限 {p.total_lots} 手{p.parts && " · 每次请求 "+p.parts+" 份"}
      </strong>
      {p.once && (
        <p>
          首仓走出{" "}
          {p.once.unit === "r" ? p.once.distance : display(p.once.distance)}
          {p.once.unit === "r" ? "R" : " " + unit} · {p.once.timeframe} 回撤后
          {p.once.confirmation === "close" ? "收盘确认市价" : "突破挂单"} · 首仓
          × {p.once.ratio}
          {p.once.catch_up && " · 允许补入"}
        </p>
      )}
      {p.daily && (
        <p>
          每日
          {p.daily === "limit"
            ? "实体回撤 × " + p.fraction + " 挂限价单"
            : "破位 + " + p.offset + " ATR14 挂突破单"}{" "}
          · 全组每日最多一次
        </p>
      )}
      {p.repeat && <p>{p.repeat} 回撤反转 · 每段首次收盘确认后市价</p>}
      {p.ladder?.length > 0 && (
        <p>
          逐档 {p.ladder.join(" / ")} 手<br />
          间距 ≥ {p.spacing && display(p.spacing)} {unit} · 触及 {p.stop_at}{" "}
          停止
        </p>
      )}
      <p>
        {step.requires_break_even ? "原仓保本后" : "无需保本"} · SL{" "}
        {p.fixed_sl || "参考柱外 0.3 ATR14"} · 单笔上限{" "}
        {step.intent.max_loss_usd} USD
      </p>
      <p>
        独立保护 {p.protect?.length || 0} 条 · OMS 全平 {p.flatten?.length || 0}{" "}
        条 · 不自动加入分批
      </p>
      <small>
        允许撤换本规则挂单 · 最大点差 {step.intent.max_spread} · 偏离{" "}
        {step.intent.max_deviation}
      </small>
    </div>
  );
}

export function ScaleProgress({ plan }: { plan: Plan }) {
  const spec = plan.approved_spec;
  if (!spec) return null;
  return (
    <>
      {spec.steps
        .filter((s) => s.condition?.scale)
        .map((step) => {
          const e = plan.conditions?.find(
            (r) => r.step_id === step.id && r.version === plan.approved_version,
          )?.evidence;
          const reservation = e?.reservation ?? e?.request;
          const reserved = e?.command ? Number(reservation?.lots) : 0;
          const used = Number(e?.used_lots ?? 0);
          const remaining =
            Number(step.condition?.scale?.total_lots) - used - reserved;
          const count =
            Number(spec.max_adds) -
            (e?.count ?? 0) -
            (e?.reservation?.count ?? Number(!!e?.command));
          return (
            <details key={step.id} className="oms-allocation">
              <summary>
                加仓 {e?.count ?? 0} / {spec.max_adds} 次 · 已成交{" "}
                {e?.used_lots ?? 0} 手 · 预占{" "}
                {e?.command
                  ? reservation?.lots
                    ? price(reservation.lots)
                    : "待核对"
                  : "0"}{" "}
                手
              </summary>
              {e && (
                <p>
                  累计额度剩余 {Math.max(0, count)} 次 ·{" "}
                  {Number.isFinite(remaining)
                    ? Number(Math.max(0, remaining).toFixed(8)) + " 手"
                    : "待核对"}
                  {(remaining < -1e-9 || count < 0) && (
                    <>
                      {" "}
                      · 已超额{count < 0 ? " " + -count + " 次" : ""}
                      {remaining < -1e-9
                        ? " " + Number((-remaining).toFixed(8)) + " 手"
                        : ""}
                      ，请核对
                    </>
                  )}
                </p>
              )}
              {e?.command && (
                <p>
                  预占 {reservation?.risk ? price(reservation.risk) : "待核对"}{" "}
                  USD ·{" "}
                  {e.pending
                    ? "挂单 #" +
                      e.pending.ticket +
                      " @ " +
                      price(e.pending.price)
                    : e.partial
                      ? "已部分成交，余量待核对"
                      : "等券商核实"}
                </p>
              )}
              {e?.last_fill && (
                <p>
                  最近成交 #{e.last_fill.ticket} · {price(e.last_fill.lots)} 手
                  @ {price(e.last_fill.price)}
                </p>
              )}
              <ScaleBasis target={e?.daily?.target} label="今日挂价" />
              <ScaleBasis target={e?.once?.target} label="首仓回撤" />
              <ScaleBasis target={e?.repeat?.target} label="周期反转" />
              {e?.last_result && (
                <>
                  <p>
                    上次处理 ·{" "}
                    {new Date(e.last_result.at).toLocaleString("zh-CN", {
                      hour12: false,
                    })}{" "}
                    · {scaleReason(e.last_result.reason)}
                  </p>
                  <ScaleBasis
                    target={e.last_result.target}
                    label="上次参考价"
                  />
                </>
              )}
              {plan.managed_positions
                ?.filter((pos) => pos.manager_plan_id === plan.id)
                .map((pos) => (
                  <p key={pos.position_id}>
                    #{pos.ticket} ·{" "}
                    {pos.position_id === e?.reference ? "参考仓" : "本计划托管"}
                    {pos.source_plan_id && pos.source_plan_id !== plan.id
                      ? " · 转入"
                      : ""}
                  </p>
                ))}
              <ScaleSummary step={step} />
            </details>
          );
        })}
    </>
  );
}
