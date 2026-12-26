import { RuleChoice } from "./RuleChoice";
import MobileSelect from "../MobileSelect";
import { Input } from "../components/ui/input";
import { Button } from "../components/ui/button";
import type { Rule } from "./PositionRules";
import type { StopPolicy } from "./trading";

export function stopSummary(p: StopPolicy) {
  if (p.mode === "cost") return "保本并覆盖已知费用";
  if (p.mode === "lock") return `锁定盈利 ${p.lock_r}R`;
  if (p.mode === "distance") return `跟踪价差 ${p.distance}`;
  return [p.once_at ? `成交后第 ${p.once_at} 根收盘` : "每根收盘",
    p.offset ? `第 ${p.offset+1} 根已收盘柱` : "刚收盘", p.atr && `${p.atr} × ATR${p.atr_period??14}`].filter(Boolean).join(" · ");
}

export default function StopFields({rule, update, disabled, symbol}: {
  rule:Rule; update:(patch:Partial<Rule>)=>void; disabled:boolean; symbol?:string;
}) {
  const trigger = rule.managed_exit!;
  const policy = trigger.protection!;
  const set = (patch: Partial<StopPolicy>, value = rule.value) =>
    update({managed_exit:{...trigger,protection:{...policy,...patch}},value});
  const continuous = policy.mode==="distance" || policy.mode==="candle";
  return <>
    {!policy.once_at && <MobileSelect label="启动条件" value={policy.start} disabled={disabled}
      items={[...(continuous ? [{value:"immediate",label:"立即启动"}] : []),
        {value:"r",label:"盈利达到 R"},{value:"above",label:"价格 ≥"},{value:"below",label:"价格 ≤"}]}
      onChange={v=>set({start:v as StopPolicy["start"]},v==="r"?"1":"")}/>}
    {policy.start!=="immediate" && <label>{policy.start==="r"?"触发 R":"触发价格"}
      <Input required inputMode="decimal" disabled={disabled} value={rule.value??""} onChange={e=>update({value:e.target.value})}/></label>}
    {policy.mode==="lock" && <label>锁定盈利 R<Input required inputMode="decimal" disabled={disabled}
      value={policy.lock_r??""} onChange={e=>set({lock_r:e.target.value})}/></label>}
    {policy.mode==="distance" && <>
      <label>跟踪价差<Input required inputMode="decimal" disabled={disabled} value={policy.distance??""}
        onChange={e=>set({distance:e.target.value})}/></label>
      {["EURUSD","USDCAD"].includes(symbol??"") && <div>{[20,50].map(n=>
        <Button type="button" variant="outline" disabled={disabled} key={n} onClick={()=>set({distance:(n/10000).toFixed(5)})}>{n} pip</Button>)}</div>}
    </>}
    {policy.mode==="candle" && <>
      <MobileSelect label="调整次数" disabled={disabled} value={policy.once_at!=null?"once":"every"}
        items={[{value:"every",label:"逐根跟随"},{value:"once",label:"只调整一次"}]}
        onChange={v=>set({start:"immediate",once_at:v==="once"?1:undefined},"")}/>
      {policy.once_at!=null && <label>成交后第几次收盘<Input type="number" required min={1} max={120}
        disabled={disabled} value={policy.once_at||""} onChange={e=>set({once_at:+e.target.value})}/></label>}
      <MobileSelect label="参考柱" disabled={disabled} value={String(policy.offset??0)}
        items={[0,1,2,3].map(n=>({value:String(n),label:n?`${n+1} · 第 ${n+1} 根已收盘柱`:"1 · 刚收盘的 K 线"}))}
        onChange={v=>set({offset:+v})}/>
      <RuleChoice disabled={disabled} checked={policy.atr!=null}
        onChange={checked=>set({atr:checked?"0.3":undefined,atr_period:undefined})}>ATR 缓冲</RuleChoice>
      {policy.atr!=null && <label>ATR 倍数<Input required inputMode="decimal" disabled={disabled}
        value={policy.atr} onChange={e=>set({atr:e.target.value})}/></label>}
      {policy.atr!=null&&<label>ATR 周期<Input type="number" required min={2} max={200} disabled={disabled}
        value={(policy.atr_period??14)||""} onChange={e=>set({atr_period:+e.target.value})}/></label>}
    </>}
  </>;
}
