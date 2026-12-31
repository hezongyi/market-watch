import { RuleChoice } from "./RuleChoice";
import TrendCard,{RuleFrame} from "./TrendCard";
import { useState } from "react";
import { Input } from "../components/ui/input";
import MobileSelect from "../MobileSelect";
import type { Order, Spec, CaptureSource, ManagedExitTrigger } from "./trading";

import ScalePolicyEditor,{maxAdds,scaleStep,preset,type Limits,type Policy} from "./ScalePolicyEditor";
export type Basis=Pick<Order,"symbol"|"order_type"|"open_price"> & {ticket?:string;position?:{initial_sl?:string|null}};
export type ScaleIn = { policy?:Policy; maximum?:string;coverStops?:boolean;coverAll?:boolean;
  templateFrame?:"H4"|"D1"; curve?:ManagedExitTrigger; threshold:string; unit:string; lots:string; stop:string; limit:string;
  until?:number; deadline:string; closeR:string; exitMode:string; sizing:string; protection:boolean;
};
export const emptyScale:ScaleIn={threshold:"", unit:"r",lots:"",stop:"",limit:"",deadline:"",
  closeR:"",exitMode:"all",sizing:"fixed_lots_v1",protection:true};

export function addScale(spec:Spec, alias:string, order:Basis, scale:ScaleIn, version:string, spread:string, deviation:string, loss:string){
  if(scale.policy){
    const step=scaleStep(alias,order,scale,{version,spread,deviation,loss});
    const p=step.condition!.scale!;
    if(!p.daily&&!p.repeat&&!p.once)throw Error("请选择加仓方式");
    if(!(Number(scale.limit)>0&&Number(p.total_lots)>0&&maxAdds(scale)>0&&Number(scale.deadline)>0))
      throw Error("请填写手数、次数、组风险和有效小时");
    if((p.daily||p.repeat)&&(!p.ladder.length||p.ladder.some(x=>!(Number(x)>0))||!Number(p.stop_at)||!Number(p.spacing)))
      throw Error("请填写档位、停止价和间距");
    spec.max_adds=maxAdds(scale);
    spec.group_budget_usd=scale.limit;
    spec.add_deadline=Math.min(spec.expires_at??Infinity,scale.until??Date.now()+Number(scale.deadline)*3600000);
    if(alias)spec.steps.push(step);else spec.pending_scale=step;
    return [step.id];
  }
  const buy=order.order_type==="buy";
  const threshold=scale.threshold;
  const entry=Number(order.open_price), initial=Number(order.position?.initial_sl);
  if((scale.unit==="r"||scale.closeR) && (!initial || (entry-initial)*(buy?1:-1)<=0))
    throw new Error("缺少原始风险距离，请核对原仓止损");
  const line=scale.unit==="trend";
  if(line && (scale.curve?.points?.length!==2 || !scale.curve.candle || !scale.protection))
    throw new Error("请确认加仓趋势线和保本前置条件");
  const reference=line?Number(scale.curve?.points?.[1].price):scale.unit==="r"?entry+(entry-initial)*Number(threshold):Number(threshold);
  if(!Number.isFinite(reference)||reference<=0 || (reference-Number(scale.stop))*(buy?1:-1)<=0)throw new Error("请核对加仓触发价和止损方向");
  if(scale.closeR && (entry+(entry-initial)*Number(scale.closeR)-reference)*(buy?1:-1)<=0)
    throw new Error("整组退出须在加仓触发之后");
  const common={symbol:order.symbol,rule_version:version,max_spread:spread,max_deviation:deviation,max_loss_usd:loss};
  const add=crypto.randomUUID();
  spec.add_deadline=Math.min(spec.expires_at??Infinity,scale.until ?? Date.now()+Number(scale.deadline)*3600000);
  spec.max_adds=1;
  spec.group_budget_usd=scale.limit;
  spec.steps.push({id:add, module:"add",trigger:alias,requires_break_even:scale.protection,
    condition:line?{kind:"boundary_v1",source:"managed_exit_v1",managed_exit:scale.curve}:{kind:buy||scale.unit==="r"?"at_or_above":"at_or_below",source:scale.unit==="r"?"mt4_r_v1":"mt4_exit_v1",threshold},
    intent:{...common,action:"open",order_type:order.order_type,price:reference.toFixed(10),lots:scale.lots,
      sl:scale.stop,sizing:scale.sizing}});
  const ids=[add];
  if(scale.closeR){
   const flat=crypto.randomUUID();
   spec.steps.push({id:flat,module:"exit",trigger:alias,targets:[alias,add],
    condition:{kind:"at_or_above",source:"mt4_r_v1",threshold:scale.closeR},
    intent:{...common,action:"close",position_step:alias,...(scale.exitMode==="half"?{original_fraction:"0.5"}:{close_remaining:true})}});
   ids.push(flat);
  }
  return ids;
}

export default function ScaleInRules({order,change,disabled,valueAtStart,source,limits}:{limits?:Limits;
  source?:CaptureSource;
  valueAtStart?:ScaleIn;order:Basis;change(value:ScaleIn|undefined):void;disabled:boolean;
}){
  const [value,setValue]=useState(valueAtStart??emptyScale);
  const [active,setActive]=useState(!!valueAtStart);
  function update(patch:Partial<ScaleIn>){
    const next={...value,...patch,...(patch.deadline!==undefined?{until:undefined}:{})}; setValue(next); change(next);
  }
  const field=(name:"threshold"|"lots"|"stop"|"limit"|"closeR"|"deadline",label:string)=>
    <label>{label}<Input placeholder={name==="deadline" && value.until ? new Date(value.until).toLocaleString() : undefined} required={name!=="closeR" && !(name==="deadline" && value.until)} disabled={disabled} inputMode="decimal"
      pattern={name==="deadline"?"[1-9][0-9]{0,3}":"[0-9]+([.][0-9]{1,10})?"}
      value={value[name]} onChange={e=>update({[name]:e.target.value})}/></label>;
  return <section className="scale-in-editor">
    {!active&&<div className="trading-field-pair">{[limits?.touch?"盘中突破":"回撤反转","每日挂单"].map((label,i)=>
      <button type="button" disabled={disabled} key={label} onClick={()=>{setActive(true);update({policy:preset(!!i,!!order.ticket,limits?.touch),deadline:"168"});}}>{label}</button>)}</div>}
    {active&&value.policy?<><ScalePolicyEditor v={value} order={order} update={update} limits={limits} disabled={disabled}/>
     <button type="button" disabled={disabled} onClick={()=>{setActive(false);setValue(emptyScale);change(undefined);}}>移除加仓</button></>:<>
    {(!limits?.touch||active)&&<RuleChoice disabled={disabled||!!limits?.touch&&!active} checked={active}
      onChange={checked=>{setActive(checked);change(checked?value:undefined);}}>{limits?.touch?"旧版市价加仓（请移除）":"同向加仓一次"}</RuleChoice>}
    {active && <>
      <p>依据{order.ticket?" #"+order.ticket:"本次入场"}，按成交时市价{order.order_type==="buy"?"买入":"卖出"}。加仓有独立止损。</p>
      <RuleChoice checked={value.protection} disabled={disabled||value.unit==="trend"}
        onChange={checked=>update({protection:checked})}>原仓已保本才加仓</RuleChoice>
      <div className="trading-field-pair">
        <MobileSelect label="加仓条件" value={value.unit} disabled={disabled} onChange={unit=>update({unit,threshold:"",
          protection:unit==="trend"||value.protection,curve:unit==="trend"&&source?{candle:{...source,timeframe:"H4"},
            boundary:{basis:"trend",confirmation:"close",direction:order.order_type==="buy"?"above":"below"}}:undefined})}
          items={[{value:"r",label:"原仓盈利 ≥ R"},{value:"price",label:order.order_type==="buy"?"Bid ≥":"Ask ≤"},...(source?[{value:"trend",label:"趋势线收盘穿越"}]:[])]}/>
        {value.curve?.candle ? <>
          <RuleFrame hasLine={value.curve.points?.length===2} label="加仓周期" disabled={disabled} value={value.curve.candle.timeframe}
            items={["H4","D1"].map(v=>({label:v,value:v}))}
            onChange={v=>update({curve:{...value.curve,candle:{...value.curve!.candle!,timeframe:v as "H4"|"D1"},points:undefined}})}/>
          <TrendCard symbol={order.symbol} side={order.order_type} candle={value.curve.candle}
            accountId={limits?.account??""} tick={limits?.tick} identity={JSON.stringify([order.ticket,source,limits?.version])} disabled={disabled}
            value={value.curve.points??[]} module="add" direction={value.curve.boundary?.direction??"below"}
            summary={"收盘"+(value.curve.boundary?.direction==="above"?"上穿":"下穿")+"后按市价加仓 · 须已保本"}
            apply={(points,frame)=>update({curve:{...value.curve,candle:{...value.curve!.candle!,timeframe:frame as "H4"|"D1"},points}})}/>
          <small>收盘{order.order_type==="buy"?"上":"下"}穿后 5 分钟内按市价加仓，须已保本。</small>
        </>:field("threshold","加仓触发值")}
        <MobileSelect label="加仓数量" value={value.sizing} disabled={disabled} onChange={sizing=>update({sizing})}
          items={[{value:"fixed_lots_v1",label:"固定手数"},{value:"risk_budget_usd_v1",label:"按风险计算"}]}/>
        {field("lots",value.sizing==="fixed_lots_v1"?"加仓手数":"手数上限")}
        {field("stop","加仓止损")}{field("limit","组风险上限（USD）")}
        {field("deadline","加仓有效小时")}{field("closeR","整组退出 R（可选）")}
      </div>
      {value.closeR && <MobileSelect label="整组退出方式" value={value.exitMode} disabled={disabled}
        onChange={exitMode=>update({exitMode})} items={[{value:"all",label:"平清全部余仓"},{value:"half",label:"逐笔平原仓的 50%"}]}/>}
      <p>加仓截止不晚于管理期限。整组退出按原仓 R 触发。{value.closeR && value.exitMode==="half"?
        "每笔按各自初始手数减半，向下取整。无法满足最小手数时不加仓。":"覆盖原仓和本次加仓的剩余手数。"}</p>
    </>}
  </>}</section>;
}

export function pendingScale(spec?:Spec):ScaleIn|undefined{
 const step=spec?.pending_scale;
 if(!step?.condition?.scale||!spec?.add_deadline)return;
 return {...emptyScale,policy:step.condition.scale,until:spec.add_deadline,
   deadline:String(Math.max(1,Math.ceil((spec.add_deadline-Date.now())/3600000))),
   maximum:String(spec.max_adds),limit:spec.group_budget_usd??"",protection:!!step.requires_break_even};
}
