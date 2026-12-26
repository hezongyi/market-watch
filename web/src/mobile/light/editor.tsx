import { useState } from "react";
import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { ExitLinePoint } from "../trading/trading";
import { displayLocalTime } from "../displayTime";
import { stamp, binding, type Drawing, type Page } from "./model";
import type { Picked } from "./Surface";
export type Editing = { draft: Drawing; count: number; index: number };
export function Anchors({
  edit,
  update,
  page,
  cursor,
  choose,
  save,
  cancel,
  digits,
}: {
  edit: Editing;
  update: (v: Editing) => void;
  page: Page;
  cursor: Picked;
  choose: (v: Picked) => void;
  save: (d: Drawing) => void;
  cancel: () => void;
  digits: number;
}) {
  const { draft, count, index } = edit;
  const [field, setField] = useState<ExitLinePoint["field"]>(
    draft.points[index]?.field || (count === 1 ? "price" : "low"),
  );
  const [manual, setManual] = useState<string | undefined>(
    draft.points[index]?.field === "price"
      ? draft.points[index].price
      : undefined,
  );
  const i = page.bars.findIndex((b) => b.start === cursor.bar.start),
    bar = page.bars[i];
  if (!bar) return <Button onClick={cancel}>行情已更新，请重新选点</Button>;
  const price =
    field === "price"
      ? (manual ?? cursor.price.toFixed(digits))
      : String(bar[field]);
  const invalid =
    bar.session_conflict ||
    !/^\d+(\.\d+)?$/.test(price) ||
    !(Number(price) > 0) ||
    !Number.isFinite(+price) ||
    (count === 2 &&
      (index === 0
        ? i === page.bars.length - 1
        : !draft.points[0] || draft.points[0].start >= bar.start));
  function move(delta: number) {
    const b = page.bars[i + delta];
    if (b) {
      choose({ bar: b, price: +b.close });
      setManual(undefined);
    }
  }
  function apply() {
    const points = draft.points.slice(0, index),
      original = draft.original.slice(0, index);
    points.push({ start: bar.start, price, field });
    original.push(stamp(bar));
    const changed = { ...draft, points, original, binding: binding(page) };
    if (index + 1 === count) save(changed);
    else {
      const old = draft.points[1],
        next = page.bars.find(
          (b) => b.start === old?.start && b.start > bar.start,
        );
      update({ draft: changed, count, index: 1 });
      if (next && old) {
        choose({ bar: next, price: +old.price });
        setField(old.field);
        setManual(old.field === "price" ? old.price : undefined);
      } else move(1);
    }
  }
  return (
    <div className="lc-editor">
      <div className="lc-row">
        <button aria-label="上一根" disabled={i <= 0} onClick={() => move(-1)}>
          <ChevronLeft />
        </button>
        <b>
          {count === 1 ? "水平线" : index ? "B" : "A"} ·{" "}
          {displayLocalTime(bar.start)}
        </b>
        <button
          aria-label="下一根"
          disabled={!page.bars[i + 1]}
          onClick={() => move(1)}
        >
          <ChevronRight />
        </button>
        <button aria-label="取消画线" onClick={cancel}>
          <X />
        </button>
      </div>
      <div className="lc-tools">
        {(
          [
            ["low", "低"],
            ["high", "高"],
            ["open", "开"],
            ["close", "收"],
            ["price", "价格"],
          ] as const
        ).map(([f, text]) => (
          <button
            key={f}
            aria-pressed={field === f}
            onClick={() => {
              setManual(undefined);
              setField(f);
            }}
          >
            {text}
          </button>
        ))}
      </div>
      <div className="lc-row">
        <Input
          aria-label="锚点价格"
          inputMode="decimal"
          value={price}
          onChange={(e) => {
            setField("price");
            setManual(e.target.value);
          }}
        />
        <Button disabled={invalid} onClick={apply}>
          {count === 2 && !index
            ? "确认 A"
            : count === 2
              ? "确认 B 并保存"
              : "保存水平线"}
        </Button>
      </div>
      {invalid && (
        <small>{index ? "终点要晚于起点" : "请选择有效价格和锚点"}</small>
      )}
    </div>
  );
}
