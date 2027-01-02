import { useState } from "react";
import { Button } from "../components/ui/button";
import { dateTimeInput, wallTimeCandidates } from "../../time/chartTime";
import { displayZone } from "../displayTime";

export type HistoryMode = "investigate" | "historical";
export type RangeInput = { from_ms: number; to_ms: number; version?: number };
export const historyLabel = (mode?: string) =>
  mode === "investigate"
    ? "原始事实复查"
    : mode === "historical"
      ? "指定版本推演"
      : "";
export default function HistoryRange({
  version,
  run,
}: {
  version: number;
  run: (mode: HistoryMode, range: RangeInput) => void;
}) {
  const zone = displayZone();
  const preset = (n: number) => {
    const end = Math.floor(Date.now() / 60000) * 60000;
    return [end - n * 86400000, end].map((t) =>
      dateTimeInput(t, zone).slice(0, 16),
    );
  };
  const [range, change] = useState(() => preset(7));
  const [revision, select] = useState(String(version));
  const [left, right] = range.map((t) => wallTimeCandidates(t, zone));
  const invalid =
    left.length !== 1 || right.length !== 1
      ? "时间不存在或有夏令时歧义，请调整"
      : left[0] >= right[0] ||
          right[0] > Date.now() ||
          right[0] - left[0] > 90 * 86400000
        ? "请选择过去最长 90 天的有效区间"
        : "";
  const bounds = { from_ms: left[0], to_ms: right[0] };
  return (
    <section className="validation-range">
      <small>{zone} · 截止时间不含在内</small>
      <div>
        {[7, 30, 90].map((n) => (
          <Button
            key={n}
            type="button"
            variant="plain"
            onClick={() => change(preset(n))}
          >
            近 {n} 天
          </Button>
        ))}
      </div>
      {range.map((v, i) => (
        <label key={i}>
          {i ? "截止" : "开始"}
          <input
            type="datetime-local"
            value={v}
            onChange={(e) =>
              change(range.map((old, k) => (k === i ? e.target.value : old)))
            }
          />
        </label>
      ))}
      {invalid && <small role="alert">{invalid}</small>}
      <Button
        type="button"
        disabled={!!invalid}
        onClick={() => run("investigate", bounds)}
      >
        按当时版本复查事实
      </Button>
      <label>
        推演版本
        <input
          type="number"
          min={1}
          max={version}
          value={revision}
          onChange={(e) => select(e.target.value)}
        />
      </label>
      <Button
        type="button"
        variant="outline"
        disabled={
          !!invalid ||
          !Number.isInteger(+revision) ||
          +revision < 1 ||
          +revision > version
        }
        onClick={() => run("historical", { ...bounds, version: +revision })}
      >
        使用指定版本推演
      </Button>
    </section>
  );
}
