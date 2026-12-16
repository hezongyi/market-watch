import type { Rule } from "./PositionRules";
import { emptyScale, type ScaleIn } from "./ScaleInRules";
import type { Recipe } from "./trading";

export function bindRecipe(item:Recipe, marketSide?:string):{rules:Rule[];scale?:ScaleIn;entry:boolean}|string {
  const {slots,steps}=item.body;
  const entry=steps[0]?.module==="entry"?steps[0]:undefined;
  if(entry){
    if(!marketSide) return "请从即时交易套用";
    if(entry.intent.action!=="open" || entry.condition?.kind!=="immediate" || !["buy","sell"].includes(entry.intent.order_type??""))
      return "请重新绑定入场条件";
    if(entry.intent.order_type!==marketSide)return "请先选择"+(entry.intent.order_type==="buy"?"买入":"卖出");
  }
  if(slots.length!==(entry?0:1)) return "请逐笔绑定持仓";
  const root=entry?.id??slots[0];
  const rules:Rule[]=[];
  let scale:ScaleIn|undefined,addId:string|undefined;
  for(const s of steps.slice(entry?1:0)){
    const {intent:i,condition:c}=s;
    if(!c || !["at_or_above","at_or_below"].includes(c.kind) ||
       !["mt4_r_v1","mt4_exit_v1"].includes(c.source??"")) return "请重新绑定行情或画线";
    if(s.priority || (s.after && s.after!==entry?.id) || (s.dependency && s.dependency!==root))
      return "请重新绑定前置规则";
    const unit=c.source==="mt4_r_v1"?"r":c.kind==="at_or_below"?"below":"above";
    if(unit==="r" && c.kind!=="at_or_above")return "请核对 R 条件";
    if(s.module==="add"){
      if(!entry || scale || s.after || s.trigger!==root || i.order_type!==marketSide ||
        (unit!=="r" && unit!==(marketSide==="buy"?"above":"below")))return "请单独绑定加仓目标";
      scale={...emptyScale,threshold:c.threshold??"",unit:unit==="r"?"r":"price",
        protection:!!s.requires_break_even,sizing:i.sizing??"fixed_lots_v1"};
      addId=s.id;
      continue;
    }
    if(i.position_step!==root || i.small_share_policy==="close_remaining")return "请核对退出范围与最小手数";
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
      i.close_remaining?"all":i.original_fraction?"part":"";
    const percent=Math.round(Number(i.original_fraction)*100);
    if(!action || (action==="part" && percent/100!==Number(i.original_fraction)))return "请核对管理动作";
    rules.push({unit,action,percent:action==="part"?String(percent):"",value:c.threshold??"",afterEntry:!!s.after});
  }
  return {rules,scale,entry:!!entry};
}
