import { useEffect, useState } from "react";
import { api, errorMessage } from "../../api";
import MobileSelect from "../MobileSelect";
import { Input } from "../components/ui/input";
import { Field, FieldLabel } from "../components/ui/field";
import { ToggleGroup, ToggleGroupItem } from "../components/ui/toggle-group";
import type { CandleStop } from "./trading";

export const defaultStop = (timeframe: string, shift: number): CandleStop => ({
  kind: "candle",
  timeframe,
  shift,
  atr_period: 14,
  atr_multiple: "0.3",
});
export const shiftName = (n: number) =>
  ["当前", "上一根", "前两根", "前三根"][n];
export function stopText(p: CandleStop, buy: boolean) {
  return (
    p.timeframe +
    " · " +
    shiftName(p.shift) +
    (buy ? "低点" : "高点") +
    (+p.atr_multiple
      ? (buy ? " − " : " + ") + p.atr_multiple + " × ATR" + p.atr_period
      : "") +
    (p.minimum_distance ? " · 最小距离 " + p.minimum_distance : "")
  );
}

type Evidence = {
  historical?: boolean;
  budget?: {lots:string; worst_risk:string; fee_usd?:string};
  budget_error?: string;
  sl?: string;
  start?: number;
  end?: number;
  high?: string;
  low?: string;
  open?: string;
  close?: string;
  message?: string;
  atr?: string;
};
export function useStopPrice(
  account_id: string,
  symbol: string,
  side: string,
  revision_id: string | undefined,
  initial_stop_v1?: CandleStop,
  sizing?: object,
) {
  const key =
    initial_stop_v1 &&
    symbol &&
    side &&
    revision_id &&
    initial_stop_v1.atr_multiple !== "" &&
    initial_stop_v1.atr_period >= 2 &&
    initial_stop_v1.atr_period <= 200
      ? JSON.stringify({
          account_id,
          symbol,
          side,
          revision_id,
          initial_stop_v1, sizing,
        })
      : "";
  const [state, set] = useState<{ key: string; value: Evidence }>();
  useEffect(() => {
    if (!key) return;
    const controller = new AbortController();
    let timer = window.setTimeout(read, 250);
    async function read() {
      if (controller.signal.aborted) return;
      let delay = JSON.parse(key).initial_stop_v1.shift ? 15000 : 3000;
      if (!document.hidden) {
        try {
          const value = await api<Evidence>(
            "/trading/entry-stop",
            JSON.parse(key),
            controller.signal,
          );
          if(value.historical)delay=60000;
          if (!controller.signal.aborted) set({ key, value });
        } catch (e) {
          if (!controller.signal.aborted)
            set({ key, value: { message: errorMessage(e) } });
        }
      }
      if (!controller.signal.aborted)
        timer = window.setTimeout(
          read,
          delay,
        );
    }
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [key]);
  return state?.key === key ? state.value : undefined;
}

export function CandleStopFields({
  value: p,
  frames,
  disabled,
  change,
}: {
  value: CandleStop;
  frames: string[];
  disabled: boolean;
  change: (p: CandleStop) => void;
}) {
  return (
    <>
      <div className="trading-field-pair">
        <Field>
          <FieldLabel>止损周期</FieldLabel>
          <MobileSelect
            label="止损周期"
            disabled={disabled}
            value={p.timeframe}
            items={frames.map((value) => ({ value, label: value }))}
            onChange={(timeframe) =>
              change({
                ...p,
                timeframe,
                atr_period: timeframe === "M1" ? 14 : p.atr_period,
              })
            }
          />
        </Field>
        <Field>
          <FieldLabel>参考 K 线 · {shiftName(p.shift)}</FieldLabel>
          <ToggleGroup
            className="entry-segment candle-shift"
            aria-label="止损 K 线偏移"
            disabled={disabled}
            value={[String(p.shift)]}
            onValueChange={(v) => {
              if (v.length) change({ ...p, shift: +v[0] });
            }}
          >
            {[0, 1, 2, 3].map((n) => (
              <ToggleGroupItem
                key={n}
                value={String(n)}
                aria-label={n + " " + shiftName(n)}
              >
                {n}
              </ToggleGroupItem>
            ))}
          </ToggleGroup>
        </Field>
        <Field>
          <FieldLabel>ATR 倍数</FieldLabel>
          <Input
            aria-label="止损 ATR 倍数"
            disabled={disabled}
            inputMode="decimal"
            value={p.atr_multiple}
            onChange={(e) => change({ ...p, atr_multiple: e.target.value })}
          />
        </Field>
        <Field>
          <FieldLabel>ATR 周期</FieldLabel>
          <Input
            aria-label="止损 ATR 周期"
            disabled={
              disabled || !Number(p.atr_multiple) || p.timeframe === "M1"
            }
            inputMode="numeric"
            value={p.atr_period || ""}
            onChange={(e) => {
              if (/^\d{0,3}$/.test(e.target.value))
                change({ ...p, atr_period: Number(e.target.value) });
            }}
          />
        </Field>
      </div>
      {p.timeframe === "M1" && <small>M1 止损仅支持 ATR14，其他周期可调整。</small>}
    </>
  );
}
