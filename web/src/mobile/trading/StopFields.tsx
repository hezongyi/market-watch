import AtrFields, { AtrToggle } from "./AtrFields";
import type { ReactNode } from "react";
import MobileSelect from "../MobileSelect";
import { Input } from "../components/ui/input";
import { Button } from "../components/ui/button";
import type { Rule } from "./PositionRules";
import type { StopPolicy } from "./trading";

export function protectionName(p: StopPolicy) {
  if (p.once_at===1 && !p.offset) return "成交柱保护";
  if (p.once_at) return "K 线一次保护";
  return p.mode==="cost" ? "保本并覆盖已知费用" : p.mode==="lock" ? "锁定盈利" : "移动保护";
}

export function stopSummary(p: StopPolicy) {
  if (p.mode === "cost") return "保本并覆盖已知费用";
  if (p.mode === "lock") return `锁定盈利 ${p.lock_r}R`;
  if (p.mode === "distance") return `跟踪价差 ${p.distance}`;
  return [p.once_at ? protectionName(p)+(p.once_at===1&&!p.offset?" · 收盘只收紧一次":` · 成交后第 ${p.once_at} 次收盘，只收紧一次`) : "每根收盘",
    p.offset ? `参考前 ${p.offset} 根` : undefined, p.atr ? `${p.atr} × ATR${p.atr_period??14}` : "无缓冲"].filter(Boolean).join(" · ");
}

export default function StopFields({rule, update, disabled, symbol, frame, side, demo}: {
  frame?: ReactNode; side?:string; demo?:boolean;
  rule:Rule; update:(patch:Partial<Rule>)=>void; disabled:boolean; symbol?:string;
}) {
  const trigger = rule.managed_exit!;
  const policy = trigger.protection!;
  const set = (patch: Partial<StopPolicy>, value = rule.value) =>
    update({managed_exit:{...trigger,protection:{...policy,...patch}},value});
  const continuous = policy.mode==="distance" || policy.mode==="candle";
  return <>
    {policy.once_at==null && <MobileSelect label="启动条件" value={policy.start} disabled={disabled}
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
        items={[...(["H1","M1"].includes(trigger.candle?.timeframe??"")?[]:[{value:"every",label:"逐根跟随"}]),{value:"once",label:"只调整一次"}]}
        onChange={v=>set({start:"immediate",once_at:v==="once"?1:undefined},"")}/>
      {policy.once_at!=null && <label>保护周期{frame}</label>}
      {policy.once_at!=null && <label>成交后第几次收盘<Input type="number" required min={1} max={120}
        disabled={disabled} value={policy.once_at||""} onChange={e=>set({once_at:+e.target.value})}/></label>}
      <div className="stop-reference"><span>参考柱</span><MobileSelect label="参考柱" disabled={disabled} value={String(policy.offset??0)}
        items={[0,1,2,3].map(n=>({value:String(n),label:n?`${n} · 前 ${n} 根`:"0 · 刚收盘"}))}
        onChange={v=>set({offset:+v})}/></div>
      <AtrToggle label="ATR 缓冲" disabled={disabled} checked={policy.atr!=null}
        onChange={checked=>set({atr:checked?"0.3":undefined,atr_period:undefined})}/>
      {policy.atr!=null && <AtrFields scope="保护" disabled={disabled}
        period={String((policy.atr_period??14)||"")} multiple={policy.atr}
        onPeriod={demo===false||trigger.candle?.timeframe==="M1"?undefined:v=>set({atr_period:+v===14?undefined:+v})} onMultiple={atr=>set({atr})}/>}
      {trigger.candle?.timeframe==="M1"&&policy.atr!=null&&(policy.atr_period??14)!==14&&
        <Button type="button" variant="outline" disabled={disabled} onClick={()=>set({atr_period:undefined})}>
          模拟 M1 仅支持 ATR14，改用 ATR14</Button>}
      {policy.once_at!=null&&<small className="stop-once-note">
        实际成交后第 {policy.once_at||"—"} 次 {trigger.candle?.timeframe} 收盘，以{policy.offset?`前 ${policy.offset} 根`:"该柱"}
        {side==="sell"?"最高价":"最低价"}{policy.atr?` ${side==="sell"?"+":"−"} ${policy.atr} × ATR${policy.atr_period??14}`:""}计算。
        只收紧一次，否则保留原止损。指定收盘后 30 分钟内执行，超时待核对。
      </small>}
    </>}
  </>;
}
