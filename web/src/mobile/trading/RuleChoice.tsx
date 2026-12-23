import { Checkbox } from "@base-ui/react/checkbox";
import { Check } from "lucide-react";
import { useId, type ReactNode } from "react";

export function RuleChoice({checked,disabled,onChange,children}:{
  checked:boolean; disabled?:boolean; onChange(value:boolean):void; children:ReactNode;
}) {
  const id=useId();
  return <Checkbox.Root className="rule-choice" checked={checked} disabled={disabled}
    onCheckedChange={onChange} aria-labelledby={id}>
    <span className="rule-choice-box" aria-hidden="true">
      <Checkbox.Indicator><Check size={15} strokeWidth={2.6}/></Checkbox.Indicator>
    </span>
    <span id={id}>{children}</span>
  </Checkbox.Root>;
}
