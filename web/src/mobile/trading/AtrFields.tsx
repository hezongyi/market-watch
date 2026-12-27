import { useId, useState } from "react";
import { ChevronDown, LockKeyhole, SlidersHorizontal } from "lucide-react";
import { Button } from "../components/ui/button";
import {
  InputGroup,
  InputGroupButton,
  InputGroupInput,
} from "../components/ui/input-group";
import { Switch } from "../components/ui/switch";
import "./atr-fields.css";

export function AtrToggle({ label, checked, disabled, onChange }: {
  label: string;
  checked: boolean;
  disabled: boolean;
  onChange(value: boolean): void;
}) {
  return <label className="atr-toggle">
    <SlidersHorizontal size={18} />
    <span>{label}</span>
    <Switch aria-label={label} checked={checked} disabled={disabled} onCheckedChange={onChange} />
  </label>;
}

type Props = {
  scope: "入场" | "止损" | "保护" | "加仓" | "平仓";
  period: string;
  multiple: string;
  disabled: boolean;
  onPeriod?: (value: string) => void;
  onMultiple: (value: string) => void;
  allowZero?: boolean;
};

// Each rule owns its values. A fixed ATR period is a capability, not a default.
export default function AtrFields({
  scope,
  period,
  multiple,
  disabled,
  onPeriod,
  onMultiple,
  allowZero,
}: Props) {
  const id = useId();
  const [open, setOpen] = useState<"period" | "multiple">();
  const entry = scope === "入场";
  const periodInvalid = !/^\d+$/.test(period) || +period < 2 || +period > 200;
  const multipleInvalid =
    !/^\d+(\.\d+)?$/.test(multiple) || (!allowZero && +multiple === 0);
  const selection = open === "period" ? onPeriod : onMultiple;
  const options =
    open === "period"
      ? ["7", "14", "20", "50"]
      : [...(allowZero ? ["0"] : []), "0.1", "0.3", "0.5", "1"];
  function control(kind: "period" | "multiple") {
    const isPeriod = kind === "period";
    const label = isPeriod ? "ATR 周期" : "ATR 倍数";
    const name = entry
      ? isPeriod
        ? label
        : "ATR" + period + " 倍数"
      : scope === "止损"
        ? scope + " " + label
        : label;
    const fieldId = entry
      ? isPeriod
        ? "plan-atr-period"
        : "plan-offset"
      : id + kind;
    const locked = isPeriod && !onPeriod;
    return (
      <div className="atr-control">
        <label htmlFor={fieldId}>{label}</label>
        <InputGroup>
          <InputGroupInput
            id={fieldId}
            aria-label={name}
            autoComplete="off"
            inputMode={isPeriod ? "numeric" : "decimal"}
            disabled={disabled || locked}
            required
            maxLength={isPeriod ? 3 : undefined}
            aria-invalid={isPeriod ? periodInvalid : multipleInvalid}
            value={isPeriod ? period : multiple}
            onFocus={() => setOpen(undefined)}
            onChange={(e) => {
              const value = e.target.value;
              if (!isPeriod) onMultiple(value);
              else if (/^\d{0,3}$/.test(value)) onPeriod?.(value);
            }}
          />
          {locked ? (
            <LockKeyhole size={15} aria-label="周期固定" />
          ) : (
            <InputGroupButton
              size="icon-sm"
              aria-label={scope + (isPeriod ? "常用周期" : "常用倍数")}
              disabled={disabled}
              aria-expanded={open === kind}
              aria-controls={open === kind ? id : undefined}
              onClick={() => setOpen(open === kind ? undefined : kind)}
            >
              <ChevronDown />
            </InputGroupButton>
          )}
        </InputGroup>
      </div>
    );
  }
  return (
    <div className="atr-fields" role="group" aria-label={scope + " ATR 参数"}>
      {control("period")}
      {control("multiple")}
      {open && selection && (
        <div className="atr-choices" id={id}>
          {options.map((v) => (
            <Button
              type="button"
              variant="plain"
              key={v}
              disabled={disabled}
              aria-pressed={(open === "period" ? period : multiple) === v}
              onClick={() => {
                if (v !== (open === "period" ? period : multiple)) selection(v);
                setOpen(undefined);
              }}
            >
              {v}
            </Button>
          ))}
        </div>
      )}
      {(periodInvalid || multipleInvalid) && (
        <small className="atr-invalid">
          {periodInvalid
            ? "ATR 周期请填 2 至 200 的整数"
            : allowZero
              ? "倍数请填 0 或正数"
              : "倍数请填正数"}
        </small>
      )}
    </div>
  );
}
