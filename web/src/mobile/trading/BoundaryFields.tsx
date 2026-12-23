import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import MobileSelect from "../MobileSelect";
import type { Rule } from "./PositionRules";
import type { Boundary } from "./trading";

export default function BoundaryFields({rule, update, disabled, draw, approved}:{
  rule:Rule;update:(patch:Partial<Rule>)=>void;disabled:boolean;draw:()=>void;approved?:string[];
}) {
  const trigger=rule.managed_exit!;
  const b=trigger.boundary!;
  function patch(next:Partial<Boundary>){
    update({...(next.confirmation && rule.exit_window_seconds && rule.exit_window_seconds===(b.confirmation==="close"?1800:30)
      ? {exit_window_seconds:next.confirmation==="close"?1800:30}:{}),managed_exit:{...trigger,boundary:{...b,...next}}});
  }
  const use=b.stop?"protection":rule.defensive?"defensive":"exit";
  const options=[
    {value:"close",label:b.basis==="price"?"收盘确认":"收盘穿越"},
    {value:"touch",label:"盘中触线"},{value:"cross",label:"盘中穿越"},{value:"retest",label:"收盘穿越后回踩"},
  ].filter(o=>b.basis==="trend" || (b.basis==="price"?o.value==="close":
    approved?.includes(`${trigger.candle?.timeframe}:${use}:${o.value}`)));
  return <>
    <MobileSelect label="判断方向" disabled={disabled} value={b.direction}
      items={[{value:"above",label:b.basis==="price"?"价格 ≥":"向上"},{value:"below",label:b.basis==="price"?"价格 ≤":"向下"}]}
      onChange={v=>patch({direction:v as Boundary["direction"]})}/>
    {b.basis==="price" && <label>收盘价格<Input disabled={disabled} required inputMode="decimal" value={b.price??""}
      onChange={e=>patch({price:e.target.value})}/></label>}
    {b.basis!=="price" && <MobileSelect label="确认方式" disabled={disabled} value={b.confirmation}
      items={options} onChange={v=>patch({confirmation:v as Boundary["confirmation"]})}/>}
    {b.confirmation==="retest" && <label>等待回踩根数<Input disabled={disabled} required type="number" min={1} max={12}
      value={b.retest_bars??3} onChange={e=>patch({retest_bars:+e.target.value})}/></label>}
    {b.basis==="trend" && <Button type="button" variant="outline" disabled={disabled} onClick={draw}>
      {trigger.points?.length===2?"查看或修改趋势线":"在图表上画"}</Button>}
    {b.basis==="sma9_v1" && <small>使用已确认收盘的 SMA9</small>}
    {b.stop && <>
      <MobileSelect label="止损目标" disabled={disabled} value={b.stop}
        items={[{value:"entry",label:"入场价"},{value:"fixed",label:"指定价格"},{value:"lock",label:"锁定盈利 R"}]}
        onChange={v=>patch({stop:v as Boundary["stop"],target:v==="lock"?"0.5":undefined})}/>
      {b.stop!=="entry" && <label>{b.stop==="fixed"?"止损价":"锁定 R"}<Input required disabled={disabled} inputMode="decimal"
        value={b.target??""} onChange={e=>patch({target:e.target.value})}/></label>}
    </>}
  </>;
}
