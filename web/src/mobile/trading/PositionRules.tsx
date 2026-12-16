import { Plus, X } from "lucide-react";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import MobileSelect from "../MobileSelect";
import type { Intent, Step } from "./trading";

export type Rule = { unit: string; value: string; action: string; percent: string; stop?:string; afterEntry?:boolean;
  targetTicket?:string; targetLabel?:string };
export function exitSteps(rules: Rule[], base: Pick<Intent, "symbol" | "rule_version" | "max_loss_usd" | "max_spread" | "max_deviation">, position_step: string): Step[] {
  return rules.map((r, i) => {
    if (!(Number(r.value) > 0)) throw new Error("触发值须大于零");
    if (r.action==="stop" && !(Number(r.stop)>0)) throw new Error("请重新填写保护止损");
    const shared = { ...base, position_step };
    return { id: "manage_" + (i+1),
      ...(r.afterEntry?{after:position_step}:{}),
      condition: { kind: r.unit === "below" ? "at_or_below" : "at_or_above",
        source: r.unit === "r" ? "mt4_r_v1" : "mt4_exit_v1", threshold: r.value },
      intent: r.action === "be" ? { ...shared, action: "modify", sl_policy: "entry_break_even_v1" }
        : r.action === "stop" ? { ...shared, action:"modify", sl:r.stop }
        : r.action === "all" ? { ...shared, action: "close", close_remaining: true }
        : { ...shared, action: "close", original_fraction: String(Number(r.percent) / 100) } };
  });
}

export default function PositionRules({rules, change, disabled, fixed=false}: {fixed?:boolean; rules: Rule[]; change(v: Rule[]): void; disabled: boolean}) {
  return <div className="trading-watch-rules">
    {!rules.length && <MobileSelect label="管理模板" disabled={disabled} value="custom"
      items={[{value:"custom",label:"自定义规则"},{value:"scale",label:"1R 保本减半 · 2R 平余仓"}]}
      onChange={v => { if (v === "scale") change([
        {unit:"r",value:"1",action:"be",percent:""},
        {unit:"r",value:"1",action:"part",percent:"50"},
        {unit:"r",value:"2",action:"all",percent:""},
      ]); }} />}
    {rules.map((r, i) => {
      const update = (patch: Partial<Rule>) => change(rules.map((old, j) => i === j ? {...old, ...patch} : old));
      return <section className="trading-step" key={i}>
        <div className="watch-rule-head"><strong>规则 {i+1}</strong>
          {r.targetLabel&&<small>{r.targetLabel}</small>}
          <Button type="button" variant="ghost" disabled={disabled} aria-label={`删除规则 ${i+1}`} onClick={() => change(rules.filter((_,j) => j !== i))}><X /></Button>
        </div>
        <div className="trading-field-pair">
          <MobileSelect label="触发条件" disabled={disabled} value={r.unit} onChange={unit => update({unit, value:""})}
            items={[{value:"r",label:"盈利达到 R"},{value:"above",label:"价格 ≥"},{value:"below",label:"价格 ≤"}]} />
          <Input aria-label="触发值" placeholder={r.unit === "r" ? "R 倍数" : "平仓侧价格"} required inputMode="decimal" disabled={disabled}
            pattern="[0-9]+([.][0-9]{1,10})?" value={r.value} onChange={e => update({value:e.target.value})} />
          <MobileSelect label="执行动作" disabled={disabled} value={r.action} onChange={action => update({action})}
            items={[{value:"be",label:"移至保本"},...(fixed?[{value:"stop",label:"收紧至指定价"}]:[]),{value:"part",label:"部分平仓"},{value:"all",label:"平全部余仓"}]} />
          {r.action==="stop" && <Input aria-label="保护止损价" required placeholder="保护止损价" inputMode="decimal" disabled={disabled}
            pattern="[0-9]+([.][0-9]{1,10})?" value={r.stop??""} onChange={e=>update({stop:e.target.value})}/>}
          {r.action === "part" && <Input aria-label="原仓百分比" required placeholder="原仓 %" inputMode="numeric" pattern="[1-9][0-9]?" disabled={disabled}
            value={r.percent} onChange={e => update({percent:e.target.value})} />}
        </div>
      </section>;
    })}
    {rules.length < 10 && <Button type="button" variant="outline" disabled={disabled}
      onClick={() => change([...rules, {unit:"r", value:"", action:"be", percent:""}])}><Plus />添加持仓规则</Button>}
  </div>;
}
