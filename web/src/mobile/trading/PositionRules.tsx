import AtrFields from "./AtrFields";
import { MobileConfirm } from "../WatchOverlays";
import { RuleChoice } from "./RuleChoice";
import { RadioGroup, RadioGroupItem } from "../components/ui/radio-group";
import BoundaryFields from "./BoundaryFields";
import StopFields from "./StopFields";
import { ArrowLeft, Plus, X } from "lucide-react";
import { HeaderIconButton } from "../components/HeaderIconButton";
import { useOverlayBack } from "../WatchOverlays";
import { useId, useRef, useState } from "react";
import { dateTimeInput, wallTimeCandidates } from "../../time/chartTime";
import { displayOffset, displayZone } from "../displayTime";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import MobileSelect from "../MobileSelect";
import ExitLinePicker from "./ExitLinePicker";
import TrendCard,{RuleFrame} from "./TrendCard";
import type { CaptureSource, Intent, ManagedExitTrigger, Step } from "./trading";

export type Rule = { cancel_entry_remainder?:true; exit_window_seconds?:number; exit_offset?:Step["exit_offset"]; group_key?:string; templateFrame?:"M1"|"H1"|"H4"|"D1"; portions?:number; defensive?:true; unit?: string; value?: string; action: string; percent: string; stop?:string; tp?:string; lots?:string; afterEntry?:boolean;
  managed_kind?:string; managed_exit?:ManagedExitTrigger; retain_broker_tp?:boolean;
  targetTicket?:string; targetLabel?:string; group?:boolean; triggerTicket?:string; groupTickets?:string[]; targetLots?:Record<string,string> };
export const referencesHolding = (rule:Rule) => rule.unit==="r" || ["after_bars","drawdown_r"].includes(rule.managed_kind??"");
export const isProtectionRule = (rule: Rule) => !!rule.defensive || ["be","stop","trail"].includes(rule.action);
export type RuleContext = { touchEntry?:boolean; accountId?:string; tick?:string; online?:boolean; unbound?:boolean; indicators?:string[]; source?:CaptureSource; symbol?:string; side?:string; currency?:string; legacyCapture?:boolean; guardFrame?:string; demo?:boolean; inheritedGuard?:string; convertGuard?():void;
  lotStep?:string;lotMin?:string;entryLots?:string;
  targets?: {value:string;label:string;lots?:string;open?:string}[] };

function estimate(rule:Rule,context?:RuleContext) {
  const selected=context?.targets?.filter(t=>!rule.groupTickets || rule.groupTickets.includes(t.value));
  const targets=selected?.length?selected:context?.entryLots?[{lots:context.entryLots,value:""}]:[];
  if(!targets.length || !targets.every(t=>Number(t.lots)>0))return rule.action==="all"?"平清余仓":"绑定持仓后核算手数";
  const step=Number(context?.lotStep||"0.01"),minimum=Number(context?.lotMin||step);
  let total=0,close=0;
  for(const t of targets){
    const units=Math.round(Number(t.lots)/step);
    const amount=rule.action==="all"||rule.action==="broker_tp"?units:
      rule.action==="portion"?Math.floor(units/(rule.portions??3)):
      rule.action==="third"?Math.floor(units/3):
      rule.action==="fixed"?Number(rule.targetLots?.[t.value]??rule.lots)/step:Math.floor(units*Number(rule.percent)/100);
    if(!Number.isFinite(amount)||Math.abs(amount-Math.round(amount))>1e-7 || amount*step<minimum-1e-9 ||
        amount>units+1e-7 || (units-amount>1e-7 && (units-amount)*step<minimum-1e-9))return "请核对平仓手数及最小余量";
    total+=units;close+=Math.round(amount);
  }
  const lots=(n:number)=>Number((n*step).toFixed(8));
  return "预计平 "+lots(close)+" 手 · 余 "+lots(total-close)+" 手";
}

const candleKinds = ["close_above","close_below","after_bars","line_above","line_below","trail_after_r"];
export const triggerNames:Record<string,string> = {
  drawdown_r:"盈利回撤", close_above:"收盘价 ≥", close_below:"收盘价 ≤", at_time:"指定时间",
  after_bars:"成交后第 N 根收盘", line_above:"收盘在线上方", line_below:"收盘在线下方",
  boundary_v1:"条件保护", protection_v1:"止损保护", net_profit:"整组净浮盈 ≥", trail_after_r:"达到 R 后移动保护", broker_tp:"券商止盈",
};
const usesLevel = (kind?:string) => !kind || ["close_above","close_below","net_profit","drawdown_r","trail_after_r"].includes(kind);

export function exitSteps(rules: Rule[], base: Pick<Intent, "symbol" | "rule_version" | "max_loss_usd" | "max_spread" | "max_deviation">, position_step: string, groupedTarget=false): Step[] {
  return rules.map((r, i) => {
    if (r.action === "broker_tp" || r.action === "clear_tp") {
      if (r.action === "broker_tp" && !(Number(r.tp) > 0)) throw new Error("请填写券商止盈价");
      return { id: "manage_" + (i+1), module: "protection", condition: {kind:"immediate"},
        intent: {...base, position_step, action:"modify", tp:r.action==="clear_tp"?"0":r.tp} };
    }
    if (r.action === "fixed" && !groupedTarget && !(Number(r.lots) > 0)) throw new Error("请填写本次平仓手数");
    if (usesLevel(r.managed_kind) && !(Number(r.value) > 0)) throw new Error("触发值须大于零");
    if (r.action==="stop" && !(Number(r.stop)>0)) throw new Error("请重新填写保护止损");
    if (r.action==="part" && !/^[1-9][0-9]?$/.test(r.percent)) throw new Error("部分平仓须填写 1–99% 的原仓比例");
    if (r.managed_kind==="drawdown_r" && !(Number(r.managed_exit?.drawdown_r)>0 && Number(r.managed_exit?.drawdown_r)<Number(r.value)))
      throw new Error("回撤幅度须大于零且小于启动盈利");
    if (r.exit_window_seconds!=null && !(Number.isInteger(r.exit_window_seconds) && r.exit_window_seconds>=1 && r.exit_window_seconds<=86400))
      throw new Error("执行窗口须为 1–86400 整秒");
    const shared = { ...base, position_step };
    const trigger = r.managed_exit;
    if (trigger?.boundary) {
      if (!trigger.candle) throw new Error("请重新选择周期");
      if (trigger.boundary.basis==="trend" && trigger.points?.length!==2) throw new Error("请选择两个趋势线锚点");
      if (trigger.boundary.stop && trigger.boundary.stop!=="entry" && !(Number(trigger.boundary.target)>0))
        throw new Error("请填写保护目标");
    }
    if (trigger?.protection) {
      const p = trigger.protection;
      if (p.mode==="candle" && !trigger.candle) throw new Error("请选择保护周期");
      if (p.once_at!=null && (!Number.isInteger(p.once_at)||p.once_at<1||p.once_at>120))throw Error("一次保护请选择第 1 到 120 次收盘");
      if (p.atr!=null && (!(Number(p.atr)>0)||!Number.isInteger(p.atr_period??14)||(p.atr_period??14)<2||(p.atr_period??14)>200))
        throw Error("请核对保护 ATR 周期与倍数");
      if(trigger.candle?.timeframe==="M1" && (p.atr_period??14)!==14)throw Error("模拟 M1 保护仅支持 ATR14");
      if (p.start!=="immediate" && !(Number(r.value)>0)) throw new Error("请填写启动条件");
      if (p.mode==="lock" && (!(Number(p.lock_r)>0) || (p.start==="r" && Number(p.lock_r)>=Number(r.value))))
        throw new Error("锁定盈利须为正数且低于触发 R");
      if (p.mode==="distance" && !(Number(p.distance)>0)) throw new Error("请填写跟踪价差");
    }
    if (r.managed_kind) {
      if (candleKinds.includes(r.managed_kind) && !trigger?.candle) throw new Error("请选择确认行情和周期");
      if (r.managed_kind.startsWith("line_") && trigger?.points?.length !== 2) throw new Error("请在图表上设置两个锚点");
      if (r.managed_kind === "after_bars" && !(Number(trigger?.after_bars) >= 1)) throw new Error("请填写成交后收盘根数");
      if (r.managed_kind === "at_time" && !trigger?.execute_at) throw new Error("请选择退出时间");
    }
    return { id: "manage_" + (i+1),
      ...exitSettings(r),
      ...(r.defensive?{defensive:true as const}:{}),
      ...(r.action==="portion"?{portions:r.portions??3,trigger:position_step,targets:[position_step],exit_scope:"selected_positions" as const}:{}),
      ...(r.action==="all"&&r.cancel_entry_remainder?{cancel_entry_remainder:true as const, trigger:position_step,
        targets:[position_step],exit_scope:"selected_positions" as const}:r.afterEntry?{after:position_step}:{}),
      ...(r.retain_broker_tp ? {retain_broker_tp:true} : {}),
      condition: r.managed_kind ? {kind:r.managed_kind, source:"managed_exit_v1",
        managed_exit:trigger ?? {}, ...(usesLevel(r.managed_kind) || (trigger?.protection && trigger.protection.start!=="immediate")?{threshold:r.value}:{})} :
        { kind: r.unit === "below" ? "at_or_below" : "at_or_above",
        source: r.unit === "r" ? "mt4_r_v1" : "mt4_exit_v1", threshold: r.value },
      intent: r.action === "be" ? { ...shared, action: "modify", sl_policy: "entry_break_even_v1" }
        : r.action === "stop" ? { ...shared, action:"modify", sl:r.stop }
        : r.action === "trail" ? { ...shared, action:"modify", sl_policy:"confirmed_trail_v1" }
        : r.action === "portion" ? {...shared, action:"close"}
        : r.action === "third" ? {...shared, action:"close",original_fraction:"1/3"}
        : r.action === "all" ? { ...shared, action: "close", close_remaining: true }
        : r.action === "fixed" ? { ...shared, action: "close", ...(groupedTarget ? {} : {lots:r.lots}) }
        : { ...shared, action: "close", original_fraction: String(Number(r.percent) / 100) } };
  });
}

export function exitSettings(r:Rule) {
  if (isProtectionRule(r) || ["broker_tp","clear_tp"].includes(r.action)) return {};
  return {exit_window_seconds:r.exit_window_seconds,
    exit_offset:r.exit_offset?{...r.exit_offset,base:r.value??""}:undefined};
}

function ExitTime({value,disabled,change}:{value?:number;disabled:boolean;change:(at?:number)=>void}) {
  const name=useId();
  const [pending,setPending]=useState("");
  const zone=displayZone();
  const text=value==null ? pending : dateTimeInput(value,zone);
  const candidates=wallTimeCandidates(text,zone);
  return <>
    <label>退出时间（{zone}）<Input type="datetime-local" aria-label="退出时间" required disabled={disabled}
      value={text} onChange={e=>{
        const raw=e.target.value;
        const times=wallTimeCandidates(raw,zone);
        setPending(raw);
        change(times.length===1 ? times[0] : undefined);
      }}/></label>
    {text && !candidates.length && <p role="alert">该时区没有这个当地时刻，请另选时间</p>}
    {candidates.length>1 && <fieldset disabled={disabled}><legend>该时刻出现两次，请选择</legend>
      <RadioGroup name={name} required disabled={disabled} value={value??null}
        onValueChange={at=>{if(typeof at==="number")change(at);}}>
        {candidates.map((at,index)=><RadioGroupItem className="time-choice" variant="row" value={at} key={at}>
          第 {index+1} 次 · {displayOffset(at)}
        </RadioGroupItem>)}
      </RadioGroup>
    </fieldset>}
  </>;
}

export default function PositionRules({rules, change, disabled, fixed=false, module, context}: {
  fixed?:boolean; rules: Rule[]; change(v: Rule[]): void; disabled: boolean; module?: "protection" | "exit"; context?:RuleContext;
}) {
  const [editing,setEditing]=useState<number>();
  const page=useRef<HTMLElement>(null);
  const back=()=>setEditing(undefined);
  useOverlayBack(page,back);
  const [drawing, setDrawing] = useState<{type:"level";index:number}>();
  const source = context?.source;
  const managed = !context?.legacyCapture;
  const targets = context?.targets ?? [];
  const boundaries = source ? [{value:"trend",label:"趋势线"},
    ...(context?.indicators?.length?[{value:"sma9_v1",label:"SMA9"}]:[])] : [];
  const actions = [
    ...(module !== "exit" ? [{value:"be",label:"移至保本"}, ...(fixed ? [{value:"stop",label:"收紧至指定价"}] : []),
      ...boundaries,...(source ? [{value:"price",label:"收盘价保护"},{value:"lock",label:"锁定盈利 R"},{value:"cost",label:"覆盖已知费用"},
        {value:"distance",label:"固定距离跟踪"},{value:"candle",label:"K 线保护"}] : []),
      ...(rules.some(r=>r.managed_kind==="trail_after_r") ? [{value:"trail",label:"移动保护"}] : [])] : []),
    ...(source ? [{value:"portion",label:"平 1 份"},{value:"third",label:"平原仓 1/3"}] : []),
    ...(module==="protection" && source ? [{value:"part",label:"按原仓比例减仓"},{value:"fixed",label:"固定手数减仓"},{value:"all",label:"市价平余仓"}]:[]),
    ...(module !== "protection" ? [{value:"part",label:"按原仓比例平仓"}, {value:"fixed",label:"固定手数平仓"}, {value:"all",label:"平全部余仓"},
      ...(managed ? [{value:"broker_tp",label:"设置券商止盈"},
        ...(targets.length ? [{value:"clear_tp",label:"清除券商止盈"}] : [])] : [])] : []),
  ];
  const oneTimeFrames = [...(context?.demo?["M1" as const]:[]),"H1" as const,"H4" as const,"D1" as const];
  const guardFrame = oneTimeFrames.find(f=>f===context?.guardFrame)??"H4";
  const [convert,setConvert]=useState(false);
  const hasGuard = rules.some(r=>r.managed_exit?.protection?.once_at===1 &&
    !r.managed_exit.protection.offset && r.managed_exit.candle?.timeframe===guardFrame &&
    Number(r.managed_exit.protection.atr)===0.3 && (r.managed_exit.protection.atr_period??14)===14);
  const addGuard=()=>{
    if(!source)return;
    change([...rules,{action:"trail",percent:"",managed_kind:"protection_v1",
      managed_exit:{candle:{...source,timeframe:guardFrame},
        protection:{mode:"candle",start:"immediate",once_at:1,offset:0,atr:"0.3"}}}]);
  };
  return <div className="trading-watch-rules">
    {module==="protection"&&context?.inheritedGuard&&<div className="entry-calculation">
      原成交柱保护 · {context.inheritedGuard} · 0.3 × ATR14
      <small>成交柱收盘只收紧一次，按原计划执行</small>
      {context.convertGuard&&source&&guardFrame===context.inheritedGuard&&!hasGuard&&rules.length<10&&
        <Button type="button" variant="outline" disabled={disabled} onClick={()=>setConvert(true)}>转为独立保护</Button>}
      {convert&&<MobileConfirm title="转为独立成交柱保护？"
        description={`保留 ${guardFrame} 与 0.3 × ATR14。原保护按计划期限恢复，转换后最晚需在指定收盘后 30 分钟内执行，超时需核对。新版本需重新审阅批准。`}
        actionLabel="转换规则" onClose={()=>setConvert(false)} onAccept={()=>{setConvert(false);context.convertGuard?.();addGuard();}}/>}
    </div>}
    {module!=="exit"&&source&&context?.guardFrame&&!hasGuard&&!context.inheritedGuard&&rules.length<10&&
      <Button type="button" className="fill-preset" variant="outline" disabled={disabled}
        onClick={addGuard}>
        <Plus/>成交柱保护 · {guardFrame} 收盘仅收紧一次</Button>}
    {!module && !rules.length && <MobileSelect label="管理模板" disabled={disabled} value="custom"
      items={[{value:"custom",label:"自定义规则"},{value:"scale",label:"1R 保本减半 · 2R 平余仓"}]}
      onChange={v => { if (v === "scale") change([
        {unit:"r",value:"1",action:"be",percent:""},
        {unit:"r",value:"1",action:"part",percent:"50"},
        {unit:"r",value:"2",action:"all",percent:""},
      ]); }} />}
    {rules.map((r, i) => {
      const update = (patch: Partial<Rule>) => change(rules.map((old, j) => i === j ? {...old, ...patch,
        ...(patch.action&&patch.action!=="all"?{cancel_entry_remainder:undefined}:{})} : old));
      const trigger = r.managed_exit ?? {};
      const kind = r.managed_kind;
      const candle = trigger.candle;
      const exit = ["all","part","fixed","portion","third"].includes(r.action);
      const groupTargets = targets.filter(target => !r.groupTickets || r.groupTickets.includes(target.value));
      const usesCondition = !trigger.protection && !["broker_tp","clear_tp"].includes(r.action);
      const boundary = (value:string,stop:boolean) => {
        if (!source || (value!=="price" && value!=="trend" && value!=="sma9_v1")) return false;
        const use=stop?"protection":module==="protection"?"defensive":"exit";
        const admitted=context?.indicators?.find(v=>v.includes(":"+use+":"));
        if (value==="sma9_v1" && !admitted) return true;
        update({...(stop?{action:"trail",group:false,portions:undefined,defensive:undefined}:{}),
          exit_offset:undefined,exit_window_seconds:stop||module==="protection"?undefined:1800,
          managed_kind:"boundary_v1",unit:undefined,value:"",
          managed_exit:{candle:{...source,timeframe:value==="sma9_v1" && admitted?.startsWith("D1:")?"D1":"H4"},
            boundary:{basis:value,direction:context?.side==="sell"?"above":"below",
              confirmation:value==="sma9_v1" && admitted?.endsWith(":touch")?"touch":"close",
              ...(stop?{stop:"entry" as const}:{})}}});
        return true;
      };
      const selectKind = (value:string) => {
        if (boundary(value,false)) return;
        if(value==="drawdown_r"){
          update({unit:undefined,managed_kind:value,value:"3",managed_exit:{drawdown_r:"1"},exit_window_seconds:30,exit_offset:undefined});
          return;
        }
        const managed = !!triggerNames[value];
        update({exit_offset:undefined,exit_window_seconds:exit && source && module!=="protection" ? (managed && value!=="net_profit"?1800:30):undefined,
          unit:managed ? undefined : value, managed_kind:managed ? value : undefined, value:"",
          managed_exit:managed ? (candleKinds.includes(value) && source ? {candle:{...source,timeframe:"H4"}} : {}) : undefined,
          group:value==="net_profit" ? true : r.group});
      };
      const triggerChoices = [{value:"r",label:"盈利达到 R"},{value:"above",label:"盘中价格 ≥"},{value:"below",label:"盘中价格 ≤"},
        ...(exit && module!=="protection"?boundaries.filter(o=>o.value!=="sma9_v1" ||
          context?.indicators?.some(v=>v.includes(":exit:"))):[]),
        ...(exit && managed ? [{value:"at_time",label:triggerNames.at_time},
          ...(source ? candleKinds.filter(k=>k!=="trail_after_r").map(value=>({value,label:triggerNames[value]})) : []),
          ...(context?.targets || context?.unbound ? [{value:"net_profit",label:triggerNames.net_profit}] : [])] : [])];
      if(exit && source && module!=="protection" && managed) triggerChoices.push({value:"drawdown_r",label:"盈利回撤"});
      const typeOf=(v:string)=>["r","net_profit","drawdown_r"].includes(v)?"profit":["at_time","after_bars"].includes(v)?"time":"price";
      const family=typeOf(kind??r.unit??"r");
      const grouped = module==="protection" && source && kind!=="trail_after_r";
      const b = trigger.boundary;
      const tracking = trigger.protection?.mode;
      const category = b?.basis==="price"?"level":b?.basis??(tracking==="distance"||tracking==="candle"?tracking:"level");
      const admitted = (use:string) => context?.indicators?.some(v=>v.includes(":"+use+":"));
      const exitOptions = actions.filter(o=>["portion","third","part","fixed","all"].includes(o.value));
      const useAction = (action:string) => {
        if(grouped && b && (action==="tighten" || exitOptions.some(o=>o.value===action))){
          const tighten=action==="tighten";
          update({action:tighten?"trail":action, defensive:tighten?undefined:true,
            portions:action==="portion"?rules.find(item=>item.portions)?.portions??3:undefined,
            group:!tighten && action==="portion" && targets.length>1,
            managed_exit:{...trigger,boundary:{...b,stop:tighten?"entry":undefined,target:undefined}}});
          return;
        }
        if (boundary(action,true)) return;
        if (["all","part","fixed","portion","third"].includes(action)) {
          update({action,exit_window_seconds:!exit && module!=="protection" && source?30:r.exit_window_seconds,defensive:module==="protection"?true:undefined,
            portions:action==="portion"?rules.find(item=>item.portions)?.portions??3:undefined,
            group:action==="portion" || r.managed_kind==="net_profit" ? true : exit ? r.group : targets.length>1,
            ...(!exit?{managed_kind:undefined,managed_exit:undefined,unit:"r",value:"1"}:{})});
          return;
        }
        if (source && (action==="lock" || action==="cost" || action==="distance" || action==="candle")) {
          const immediate = action==="distance" || action==="candle";
          update({action:"trail",defensive:undefined,portions:undefined,group:false,unit:undefined,value:immediate?"":"1",managed_kind:"protection_v1",
            managed_exit:{...(action==="candle"?{candle:{...source,timeframe:"H4" as const}}:{}),
              protection:{mode:action,start:immediate?"immediate":"r",...(action==="lock"?{lock_r:"0.5"}:{}),
                ...(action==="distance" && ["EURUSD","USDCAD"].includes(context?.symbol??"")?{distance:"0.00200"}:{})}}});
        } else if (action === "trail" && source) {
          update({action, defensive:undefined,portions:undefined,group:false, unit:undefined, value:"", managed_kind:"trail_after_r",
            managed_exit:{candle:{...source,timeframe:"H4"}}});
        } else if (["all","part","fixed","portion","third"].includes(action) && exit) {
          update({action});
        } else {
          update({action,tp:action==="broker_tp"?r.value:undefined,exit_offset:undefined,exit_window_seconds:undefined, defensive:undefined,portions:undefined,group:false, managed_kind:undefined, managed_exit:undefined, unit:r.unit ?? "r", value:r.value || "1"});
        }
      };
      const full=module==="exit" || (!module && !isProtectionRule(r));
      const actionOptions=full?actions.filter(option=>{
        if(!["broker_tp","clear_tp"].includes(option.value))return module==="exit" || ["all","third","portion","fixed","part"].includes(option.value);
        if(!exit)return true;
        if(option.value==="clear_tp")return !!targets.length;
        return r.action==="all" && !kind && !r.exit_offset && r.unit===(context?.side==="sell"?"below":"above")
          && Number(r.value)>0 && targets.every(t=>!t.open || (context?.side==="sell"?Number(r.value)<Number(t.open):Number(r.value)>Number(t.open)));
      }):actions;
      const title=triggerNames[kind??""]??(r.unit==="r"?"盈利达到 R":r.unit==="below"?"盘中价格 ≤":"盘中价格 ≥");
      if(full && editing!==i) return <Button type="button" variant="outline" key={i} disabled={disabled} onClick={()=>setEditing(i)}>
        {title} {r.value} · {actions.find(a=>a.value===r.action)?.label}</Button>;
      const lineDirection=b?.direction??(kind==="line_above"?"above":"below");
      const crossing=lineDirection==="above"?"向上":"向下";
      const lineTrigger=b?{touch:"盘中"+crossing+"触线",cross:"盘中"+crossing+"穿越",close:"收盘"+crossing+"穿越",
        retest:`收盘${crossing}穿越后 ${b.retest_bars??3} 根内回踩`}[b.confirmation]:
        (kind==="line_above"?"收盘高于趋势线":"收盘低于趋势线");
      const lineAction=b?.stop==="entry"?"收紧至入场价":b?.stop==="fixed"?"收紧至 "+(b.target||"指定价"):
        b?.stop==="lock"?"锁定 "+(b.target||"指定")+"R":r.action==="part"?"平原仓 "+(r.percent||"指定比例")+"%":
        r.action==="portion"?"平 1/"+(r.portions??3):r.action==="third"?"平原仓 1/3":
        r.action==="fixed"?"平 "+(r.lots||"指定")+" 手":"平清余仓";
      const frameSelector=candle && <RuleFrame hasLine={trigger.points?.length===2} label="确认 K 线周期" disabled={disabled} value={candle.timeframe}
            items={(trigger.protection?.once_at!=null?oneTimeFrames:["H4","D1"]).map(value=>({value,label:value})).filter(o=>b?.basis!=="sma9_v1" ||
              context?.indicators?.includes(o.value+":"+(b.stop?"protection":r.defensive?"defensive":"exit")+":"+b.confirmation))}
            onChange={value=>update({managed_exit:{...trigger,candle:{...candle,timeframe:value as typeof candle.timeframe},points:undefined}})}/>;
      const fields=<section className="trading-step" key={i}>
        <div className="watch-rule-head"><strong>{full?"退出条件":"规则 "+(i+1)}</strong>
          {r.targetLabel&&<small>{r.targetLabel}</small>}
          <Button type="button" variant="ghost" disabled={disabled} aria-label={`删除规则 ${i+1}`} onClick={() => {back();change(rules.filter((_,j) => j !== i));}}>{full?"删除":<X />}</Button>
        </div>
        <div className="trading-field-pair" data-once={trigger.protection?.once_at!=null||undefined}>
          {full && exit && <MobileSelect label="平仓类型" value={family} disabled={disabled}
            items={[{value:"price",label:"价格"},{value:"profit",label:"盈利"},...(managed?[{value:"time",label:"时间"}]:[])]}
            onChange={v=>selectKind(v==="profit"?"r":v==="time"?"at_time":context?.side==="sell"?"below":"above")}/>}
          {grouped ? <>
            <MobileSelect label="保护类型" disabled={disabled} value={category}
              items={[{value:"level",label:"价格 / R 保护"},{value:"distance",label:"固定距离跟踪"},
                {value:"candle",label:"K 线保护"},{value:"trend",label:"趋势线保护"},
                ...(admitted("protection")||admitted("defensive")?[{value:"sma9_v1",label:"指标保护 · SMA9"}]:[])]}
              onChange={v=>{
                if(v==="level")useAction("be");
                else if(v==="sma9_v1"&&!admitted("protection")){
                  const match=context?.indicators?.find(x=>x.includes(":defensive:"))!;
                  update({action:"all",defensive:true,group:false,portions:undefined,managed_kind:"boundary_v1",
                    managed_exit:{candle:{...source,timeframe:match.startsWith("D1:")?"D1":"H4"},
                      boundary:{basis:"sma9_v1",direction:context?.side==="sell"?"above":"below",
                        confirmation:match.endsWith(":touch")?"touch":"close"}}});
                } else useAction(v);
              }}/>
            {b && b.basis!=="price" ? <MobileSelect label="执行动作" disabled={disabled}
              value={b.stop?"tighten":r.action} onChange={useAction}
              items={[...(b.basis!=="sma9_v1" || context?.indicators?.includes(candle?.timeframe+":protection:"+b.confirmation)
                ?[{value:"tighten",label:"收紧止损"}]:[]),
                ...(b.basis!=="sma9_v1" || context?.indicators?.includes(candle?.timeframe+":defensive:"+b.confirmation)
                  ?exitOptions:[])]}/>
              : category==="level" && <MobileSelect label="执行动作" disabled={disabled} onChange={useAction}
                  value={b?.basis??tracking??r.action} items={actions.filter(o=>!["trend","distance","candle","sma9_v1","trail"].includes(o.value))}/>}
          </> : <MobileSelect label="执行动作" disabled={disabled} value={b?.stop?b.basis:tracking??r.action} onChange={useAction} items={actionOptions} />}
          {r.action==="portion" && rules.findIndex(x=>x.action==="portion")!==i && <small>共用分批 · 共 {r.portions??3} 份</small>}
          {r.action==="portion" && rules.findIndex(x=>x.action==="portion")===i && <MobileSelect label="共分几份" value={String(r.portions??3)} disabled={disabled}
            items={Array.from({length:9},(_,n)=>({label:`分 ${n+2} 份`,value:String(n+2)}))}
            onChange={value=>change(rules.map(old=>old.action==="portion"?{...old,portions:+value}:old))}/>}
          {trigger.boundary && <BoundaryFields rule={r} update={update} disabled={disabled} approved={context?.indicators}/>}
          {trigger.protection && <StopFields frame={frameSelector} side={context?.side} demo={context?.demo} rule={r} update={update} disabled={disabled} symbol={context?.symbol}/>}
          {usesCondition && <>
            {r.action !== "trail" && !(grouped && b) && <MobileSelect label="触发条件" disabled={disabled} value={trigger.boundary?.basis ?? kind ?? r.unit ?? "r"}
              onChange={selectKind} items={full?triggerChoices.filter(o=>typeOf(o.value)===family):triggerChoices} />}
            {usesLevel(kind) && <label>{full && (kind==="drawdown_r"?"启动盈利（R）":r.unit==="r"?"目标盈利（R）":kind==="net_profit"?"整组净浮盈":"触发价格")}<Input aria-label="触发值" placeholder={kind==="drawdown_r"?"启动盈利（R）":r.unit === "r" || r.action === "trail" ? "R 倍数"
              : kind === "net_profit" ? `净浮盈（${context?.currency || "账户币种"}）` : "触发价格"} required inputMode="decimal" disabled={disabled}
              pattern="[0-9]+([.][0-9]{1,10})?" value={r.value??""} onChange={e => update({value:e.target.value})} /></label>
            }
          </>}
          {kind==="drawdown_r" && <label>回撤幅度（R）<Input inputMode="decimal" value={trigger.drawdown_r??""} disabled={disabled}
            onChange={e=>update({managed_exit:{...trigger,drawdown_r:e.target.value}})}/></label>}
          {full && exit && source && (["above","below"].includes(r.unit??"") && !kind || kind?.startsWith("close_")) && <>
            <RuleChoice disabled={disabled} checked={!!r.exit_offset}
              onChange={checked=>update({exit_offset:checked?{base:r.value??"",multiplier:"0.3",timeframe:"H4"}:undefined,exit_window_seconds:r.exit_window_seconds??(kind?1800:30)})}>ATR14 偏移</RuleChoice>
            {r.exit_offset && <><MobileSelect label="参考 K 线周期" value={r.exit_offset.timeframe} disabled={disabled}
              items={["H4","D1"].map(value=>({value,label:value}))} onChange={v=>update({exit_offset:{...r.exit_offset!,reference:undefined,timeframe:v as "H4"|"D1"}})}/>
              <AtrFields scope="平仓" period="14" multiple={r.exit_offset.multiplier} disabled={disabled}
                onMultiple={multiplier=>update({exit_offset:{...r.exit_offset!,reference:undefined,multiplier}})}/></>}
          </>}
          {full && exit && r.exit_window_seconds!=null && <details><summary>更多设置</summary><label>执行窗口（秒）<Input type="number" min={1} max={86400}
            disabled={disabled} value={r.exit_window_seconds||""} onChange={e=>update({exit_window_seconds:Number(e.target.value)})}/></label></details>}
          {trigger.protection?.once_at==null&&frameSelector}
          {kind==="at_time" && <ExitTime value={trigger.execute_at} disabled={disabled}
            change={execute_at=>update({managed_exit:{...trigger,execute_at}})}/>}
          {kind==="after_bars" && <>
            <Input type="number" min={1} max={120} required aria-label="成交后收盘根数" placeholder="第几根收盘" disabled={disabled}
              value={trigger.after_bars ?? ""} onChange={e=>update({managed_exit:{...trigger,after_bars:e.target.value ? +e.target.value : undefined}})} />
            <Input inputMode="decimal" aria-label="仅当低于指定 R" placeholder="低于 R 时才平仓（可选）" disabled={disabled}
              value={trigger.below_r ?? ""} onChange={e=>update({managed_exit:{...trigger,below_r:e.target.value || undefined}})} />
          </>}
          {r.exit_window_seconds==null && kind && !trigger.protection && !trigger.boundary && kind!=="net_profit" && <label>执行窗口（分钟）<Input type="number" min={1} max={1440} required disabled={disabled}
            value={trigger.window_minutes ?? 30} onChange={e=>update({managed_exit:{...trigger,window_minutes:+e.target.value}})}/></label>}
          {(kind?.startsWith("line_")||b?.basis==="trend")&&candle&&<TrendCard
            symbol={context?.symbol??""} side={context?.side??""} accountId={context?.accountId??""}
            online={context?.online} tick={context?.tick} candle={candle} value={trigger.points??[]} disabled={disabled}
            identity={JSON.stringify([i,kind,r.targetTicket,r.group_key,context?.source,context?.targets?.map(t=>t.value)])}
            module={module==="protection"||r.defensive||b?.stop?"protection":"exit"}
            summary={lineTrigger+" · "+lineAction} direction={lineDirection}
            apply={(points,frame)=>update({managed_exit:{...trigger,candle:{...candle,timeframe:frame as "H4"|"D1"},points}})}/>}
          {exit && !kind && ["above", "below"].includes(r.unit ?? "") && context?.source && <Button type="button" variant="outline" disabled={disabled}
            onClick={()=>setDrawing({type:"level",index:i})}>{r.value?"从图表重新选价":"从图表取价"}</Button>}
          {r.action==="stop" && <Input aria-label="保护止损价" required placeholder="保护止损价" inputMode="decimal" disabled={disabled}
            pattern="[0-9]+([.][0-9]{1,10})?" value={r.stop??""} onChange={e=>update({stop:e.target.value})}/>}
          {r.action==="broker_tp" && <Input aria-label="券商止盈价" required placeholder="券商止盈价（整票余仓）" inputMode="decimal" disabled={disabled}
            pattern="[0-9]+([.][0-9]{1,10})?" value={r.tp??""} onChange={e=>update({tp:e.target.value})}/>}
          {context?.touchEntry&&r.action==="all"&&<>
            <RuleChoice disabled={disabled} checked={r.cancel_entry_remainder===true}
              onChange={checked=>update({cancel_entry_remainder:checked?true:undefined})}>全平时撤销首仓剩余挂单</RuleChoice>
            <small>{r.cancel_entry_remainder?"仅平触发时已确认的持仓。撤单确认前仍可能成交，新成交不追加平仓。":"未勾选时，首仓剩余挂单仍可能成交。"}</small>
          </>}
          {r.action==="fixed" && (!r.group || !targets.length) && <Input aria-label="平仓手数" required placeholder="平仓手数" inputMode="decimal" disabled={disabled}
            pattern="[0-9]+([.][0-9]{1,10})?" value={r.lots??""} onChange={e=>update({lots:e.target.value})}/>}
          {r.action === "part" && <Input aria-label="原仓百分比" required placeholder="原仓 %" inputMode="numeric" pattern="[1-9][0-9]?" disabled={disabled}
            value={r.percent} onChange={e => update({percent:e.target.value})} />}
          {exit && r.action!=="portion" && (targets.length>1 || context?.unbound) && <MobileSelect label="退出范围" value={(r.group ?? context?.unbound)?"group":"individual"}
            items={[{value:"individual",label:"逐笔判断"},{value:"group",label:targets.length ? `整组 · 所选 ${groupTargets.length} 笔` : "整组统一触发"}]}
            onChange={value=>update({group:value==="group"})} disabled={disabled||kind==="net_profit"} />}
          {exit && targets.length>0 && !kind && r.unit!=="r" && <RuleChoice checked={!!r.retain_broker_tp} disabled={disabled}
              onChange={checked=>update({retain_broker_tp:checked})}>保留同价位已有券商止盈</RuleChoice>}
          {r.group && targets.map(target=><RuleChoice key={target.value} checked={groupTargets.includes(target)} disabled={disabled} onChange={checked=>{
              const next = checked ? [...groupTargets.map(t=>t.value),target.value]
                : groupTargets.filter(t=>t!==target).map(t=>t.value);
              update({groupTickets:next, triggerTicket:next.includes(r.triggerTicket ?? "") ? r.triggerTicket : undefined});
            }}>{target.label}</RuleChoice>)}
          {r.group && referencesHolding(r) && groupTargets.length>1 && <MobileSelect label="参考持仓" value={r.triggerTicket ?? ""}
            items={[{value:"",label:"请选择参考持仓"},...groupTargets]} onChange={value=>update({triggerTicket:value})} disabled={disabled} />}
          {r.group && r.action==="fixed" && groupTargets.map(target=><label key={target.value}>{target.label} 平仓手数
            <Input inputMode="decimal" required disabled={disabled} value={r.targetLots?.[target.value] ?? ""}
              onChange={event=>update({targetLots:{...r.targetLots,[target.value]:event.target.value}})}/></label>)}
        </div>
        {typeof drawing==="object" && drawing.type==="level" && drawing.index===i && context?.source && <ExitLinePicker
          symbol={context.symbol ?? ""} side={context.side ?? ""} candle={{...context.source,timeframe:"H4"}} value={[]}
          single close={()=>setDrawing(undefined)} apply={points=>{update({value:points[0]?.price ?? ""});setDrawing(undefined);}} />}
      </section>;
      if(!full) return fields;
      return <section key={i} ref={page} aria-label="编辑平仓规则" className="trading-full-page plan-entry-page mobile-controls exit-editor" data-mobile-overlay="true">
        <header className="trading-full-header"><HeaderIconButton icon={ArrowLeft} label="返回计划" onClick={back}/>
          <div className="plan-entry-heading"><h1>平仓规则</h1><small>{context?.symbol} · {r.group?"整组统一触发":"逐笔判断"}</small></div></header>
        <div className="trading-full-scroll plan-entry-scroll">{fields}</div>
        <footer className="plan-entry-actions"><span>{exit?estimate(r,context):actions.find(a=>a.value===r.action)?.label}</span>
          <Button type="button" onClick={back}>完成</Button></footer>
      </section>;
    })}
    {!module && rules.length<10 && <Button type="button" variant="outline" disabled={disabled}
      onClick={()=>{setEditing(rules.length);change([...rules,{action:"all",percent:"",unit:"r",value:"1",group:targets.length>1,exit_window_seconds:source?30:undefined}]);}}>
      <Plus/>添加平仓规则</Button>}
    {rules.length < 10 && <Button type="button" variant="outline" disabled={disabled}
      onClick={() => {if(module==="exit")setEditing(rules.length);change([...rules, {exit_window_seconds:module==="exit" && source?30:undefined,unit:"r", value:module==="protection"?"1":"", action:module === "exit" ? "all" : "be",group:module==="exit" && (context?.unbound || targets.length>1) ? true : undefined, percent:""}]);}}>
      <Plus />{module === "protection" ? "添加保护规则" : module === "exit" ? "添加平仓规则" : "添加持仓规则"}
    </Button>}
  </div>;
}
