import type { Rule } from "./PositionRules";
import { emptyScale, type ScaleIn } from "./ScaleInRules";
import type { CaptureSource, Recipe } from "./trading";

export type RecipeBinding = {rules:Rule[];scale?:ScaleIn;entry:boolean;slots:Record<string,string>;addTarget?:string};

export function templateNeedsBinding(item:Recipe) {
  if(item.body.steps[0]?.module==="entry") return false;
  return item.body.steps.some(s=>s.module==="add") || item.body.slots.length>1;
}

export function bindRecipe(item:Recipe, marketSide?:string, slotTargets:Record<string,string> = {}):RecipeBinding|string {
  const {slots,steps}=item.body;
  const entry=steps[0]?.module==="entry"?steps[0]:undefined;
  if(entry){
    if(!marketSide) return "请从即时交易套用";
    if(entry.intent.action!=="open" || (entry.condition?.kind!=="immediate" &&
        !(entry.condition?.entry_shape && ["price_signal","candle_capture"].includes(entry.condition.kind))) ||
       !["buy","sell","buy_limit","sell_limit","buy_stop","sell_stop"].includes(entry.intent.order_type??""))
      return "请重新绑定入场条件";
    if(!entry.intent.order_type?.startsWith(marketSide))return "请先选择"+(marketSide==="buy"?"买入":"卖出");
  } else {
    const hasAdd=steps.some(s=>s.module==="add");
    if(hasAdd){
      if(slots.length!==1) return "请逐项绑定加仓目标";
      const target=slotTargets[slots[0]];
      if(!target) return "请选择加仓目标持仓";
      const adds=steps.filter(s=>s.module==="add");
      if(adds.length!==1) return "请核对加仓模板";
      const add=adds[0];
      const others=steps.filter(s=>s!==add);
      if(others.some(s=>s.module!=="exit" || !s.targets?.length)) return "请核对加仓模板";
      const scale:ScaleIn={...emptyScale,threshold:add.condition?.threshold??"",
        unit:add.condition?.source==="mt4_r_v1"?"r":"price",protection:!!add.requires_break_even,
        sizing:add.intent.sizing??"fixed_lots_v1"};
      if(add.condition?.scale)scale.policy={...add.condition.scale,total_lots:"",ladder:[]};
      if(add.condition?.protection_shape?.boundary?.basis==="trend"){
        scale.unit="trend";
        scale.templateFrame=scaleFrame(add.condition.protection_shape.timeframe);
        scale.curve={boundary:add.condition.protection_shape.boundary};
      }
      const exit=others[0];
      if(exit){
        if(exit.condition?.source!=="mt4_r_v1" || exit.condition?.kind!=="at_or_above") return "请重新绑定整组退出";
        if(exit.intent.original_fraction && Number(exit.intent.original_fraction)!==0.5) return "请重新绑定整组退出";
        scale.closeR=exit.condition.threshold??"";
        scale.exitMode=exit.intent.close_remaining?"all":"half";
      }
      return {rules:[],scale,entry:false,slots:{...slotTargets},addTarget:target};
    }
    if(slots.length>1 && slots.some(slot=>!slotTargets[slot])) return "请选择目标持仓";
  }
  const root=entry?.id??slots[0];
  const stepTargets=new Map<string,string>();
  const rules:Rule[]=[];
  let scale:ScaleIn|undefined,addId:string|undefined;
  for(const s of steps.slice(entry?1:0)){
    const {intent:i,condition:c}=s;
    if(!c || (!c.scale && !c.exit_shape && !c.protection_shape && (!["at_or_above","at_or_below"].includes(c.kind) ||
       !["mt4_r_v1","mt4_exit_v1"].includes(c.source??"")))) return "请重新绑定行情或画线";
    const targetRef=s.intent.position_step ?? s.trigger ?? s.dependency ?? (entry?root:slots[0]);
    const targetTicket=stepTargets.get(targetRef) ??
      (slotTargets[targetRef] ?? (entry?undefined:(slots.length===1?slotTargets[slots[0]]:undefined)));
    if(!entry && slots.length>1 && !targetTicket) return "请选择目标持仓";
    if(s.priority || (s.after && s.after!==entry?.id && s.after!==targetRef))
      return "请重新绑定前置规则";
    const unit=c.source==="mt4_r_v1"?"r":c.kind==="at_or_below"?"below":"above";
    if(unit==="r" && c.kind!=="at_or_above")return "请核对 R 条件";
    if(s.module==="add"){
      if(!entry || scale || s.after || s.trigger!==root || i.order_type!==marketSide ||
        (!c.scale && unit!=="r" && unit!==(marketSide==="buy"?"above":"below")))return "请单独绑定加仓目标";
      scale={...emptyScale,threshold:c.threshold??"",unit:unit==="r"?"r":"price",
        protection:!!s.requires_break_even,sizing:i.sizing??"fixed_lots_v1"};
      if(c.scale)scale.policy={...c.scale,total_lots:"",ladder:[]};
      if(c.protection_shape?.boundary?.basis==="trend"){
        scale.unit="trend";
        scale.templateFrame=scaleFrame(c.protection_shape.timeframe);
        scale.curve={boundary:c.protection_shape.boundary};
      }
      addId=s.id;
      if(targetTicket)stepTargets.set(s.id,targetTicket);
      continue;
    }
    if(i.position_step!==root || i.small_share_policy==="close_remaining") {
      if(entry) return "请核对退出范围与最小手数";
    }
    if (c.exit_shape || s.portions || s.defensive || c.protection_shape) {
      const x=c.exit_shape;
      const scoped=x?.scope && !entry && !!s.targets?.length && slots.length>=1;
      const tickets=scoped?s.targets!.map(slot=>slotTargets[slot]).filter(Boolean):undefined;
      if(tickets && slots.length>1 && (!tickets.every(Boolean) || new Set(tickets).size!==tickets.length))return "请为每个位置绑定不同的持仓";
      const managed=!!c.protection_shape || c.source==="managed_exit_v1";
      const shape=c.protection_shape;
      const action=s.portions?"portion":i.action==="modify"?"trail":i.close_remaining?"all":
        i.original_fraction==="1/3"?"third":i.original_fraction?"part":"fixed";
      rules.push({unit:managed?undefined:unit,action,exit_window_seconds:x?.seconds,
        exit_offset:x?.offset?{...x.offset,base:""}:undefined,
        group:!!scoped,groupTickets:tickets?.length?tickets:undefined,triggerTicket:scoped?targetTicket:undefined,defensive:s.defensive,portions:s.portions,
        percent:action==="part"?String(Number(i.original_fraction)*100):"",value:c.threshold??"",
        targetTicket,afterEntry:!!s.after,managed_kind:managed?c.kind:undefined,
        managed_exit:managed?{protection:shape?.protection,boundary:shape?.boundary,drawdown_r:x?.drawdown_r,after_bars:x?.after_bars,below_r:x?.below_r}:undefined,
        templateFrame:shape?.timeframe??x?.timeframe});
      continue;
    }
    if(s.targets?.length){
      if(!scale || !addId || scale.closeR || s.trigger!==root || s.after || unit!=="r" ||
        s.targets.join()!==[root,addId].join() || (!i.close_remaining && Number(i.original_fraction)!==0.5))
        return "请重新绑定整组退出";
      scale.closeR=c.threshold??"";
      scale.exitMode=i.close_remaining?"all":"half";
      continue;
    }
    if(scale || s.trigger || rules.length>=10)return "请核对执行顺序";
    const action=i.sl_policy==="entry_break_even_v1"?"be":i.action==="modify"?"stop":
      i.close_remaining?"all":i.original_fraction==="1/3"?"third":i.original_fraction?"part":"";
    const percent=Math.round(Number(i.original_fraction)*100);
    if(!action || (action==="part" && percent/100!==Number(i.original_fraction)))return "请核对管理动作";
    rules.push({unit,action,percent:action==="part"?String(percent):"",value:c.threshold??"",afterEntry:!!s.after,
      targetTicket,targetLabel:targetTicket?"#"+targetTicket:undefined});
    if(targetTicket)stepTargets.set(s.id,targetTicket);
  }
  return {rules,scale,entry:!!entry,slots:{...slotTargets}};
}

export function rebindRules(rules: Rule[], source?:CaptureSource) {
  return rules.map(r=>{
    const {templateFrame,...rule}=r;
    if (!templateFrame || !source) return r;
    return {...rule,managed_exit:{...rule.managed_exit,candle:{...source,timeframe:templateFrame}}};
  });
}

export function rebindScale(scale?:ScaleIn, source?:CaptureSource):ScaleIn|undefined {
  if(scale?.unit!=="trend")return scale;
  const timeframe=scale.templateFrame??scale.curve?.candle?.timeframe??"H4";
  if(timeframe!=="H4"&&timeframe!=="D1")throw new Error("加仓趋势线仅支持 H4 或 D1");
  return {...scale,templateFrame:source?undefined:timeframe,curve:{boundary:scale.curve?.boundary,
    candle:source?{...source,timeframe}:undefined}};
}

function scaleFrame(frame?:string) {
  if (frame==="H4" || frame==="D1" || frame===undefined) return frame;
  throw Error("加仓趋势线仅支持 H4 或 D1");
}
