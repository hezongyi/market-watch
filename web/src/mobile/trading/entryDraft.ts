import type { ScaleIn } from "./ScaleInRules";
import type { Plan } from "./trading";
import type { Rule } from "./PositionRules";

// Only round-trip rule shapes the editor can reproduce without losing dependencies.
export function restoreEntry(plan?:Plan) {
  const spec=plan?.spec;
  const entry=spec?.steps[0];
  if (!spec || spec.schema_version!==2 || (!spec.entry_deadline && spec.entry_policy?.mode!=="touch_v1") || spec.split_entry ||
      entry?.id!=="entry" || entry.module!=="entry" || entry.intent.entry_policy==="candle_capture_v1" ||
      spec.max_adds && spec.max_adds!==1 && !spec.steps.some(s=>s.condition?.scale)) return;
  const add=spec.steps.find(step=>step.module==="add");
  let scale:ScaleIn|undefined;
  if(add?.condition?.scale && spec.add_deadline && spec.group_budget_usd){
    const p=add.condition.scale;
    scale={policy:p,maximum:String(spec.max_adds),coverStops:!!p.protect?.length,coverAll:!!p.flatten?.length,
      protection:!!add.requires_break_even,limit:spec.group_budget_usd,until:spec.add_deadline,deadline:String(Math.max(1,Math.ceil((spec.add_deadline-Date.now())/3600000))),
      threshold:"",lots:"",stop:"",unit:"r",closeR:"",exitMode:"all",sizing:"fixed_lots_v1"};
  }else if (add) {
    if (!spec.add_deadline || !spec.group_budget_usd || add.trigger!==entry.id ||
        (!add.condition?.threshold && add.condition?.kind!=="boundary_v1") || !add.intent.sl || !add.intent.lots || add.after) return;
    scale={threshold:add.condition?.threshold??"", curve:add.condition?.managed_exit, unit:add.condition?.managed_exit?"trend":add.condition?.source==="mt4_r_v1"?"r":"price",
      lots:add.intent.lots, stop:add.intent.sl, limit:spec.group_budget_usd, deadline:"",
      until:spec.add_deadline, closeR:"", exitMode:"all", sizing:add.intent.sizing??"fixed_lots_v1",
      protection:!!add.requires_break_even};
  } else if (spec.group_budget_usd || spec.add_deadline) return;
  const rules:Rule[]=[];
  for (const step of spec.steps.slice(1)) {
    if (step===add) continue;
    const {intent:i,condition:c}=step;
    if (scale && add && step.targets?.length===2 && step.targets.includes(entry.id) &&
        step.targets.includes(add.id) && step.trigger===entry.id && !scale.closeR && !step.after &&
        c?.source==="mt4_r_v1" && c.threshold && c.kind==="at_or_above" &&
        (i.close_remaining || Number(i.original_fraction)===0.5)) {
      scale.closeR=c.threshold;
      scale.exitMode=i.close_remaining?"all":"half";
      continue;
    }
    if (!c || (!step.portions && !step.cancel_entry_remainder && (step.targets?.length || step.trigger)) || step.priority || i.position_step!==entry.id ||
        (step.after && step.after!==entry.id) || (!c.managed_exit &&
        !["mt4_r_v1","mt4_exit_v1"].includes(c.source??"") && c.kind!=="immediate")) return;
    const action=i.action==="modify" && i.tp!=null && c.kind==="immediate" ? (Number(i.tp)?"broker_tp":"clear_tp")
      : step.portions?"portion":i.original_fraction==="1/3"?"third":i.original_fraction?"part":i.close_remaining?"all":i.action==="close" && i.lots?"fixed":
      i.sl_policy==="entry_break_even_v1"?"be":i.sl_policy==="confirmed_trail_v1"?"trail":i.sl?"stop":undefined;
    if (!action) return;
    rules.push({action,cancel_entry_remainder:step.cancel_entry_remainder,exit_offset:step.exit_offset,exit_window_seconds:step.exit_window_seconds,portions:step.portions,defensive:step.defensive,unit:c.source==="mt4_r_v1"?"r":c.kind==="at_or_below"?"below":"above",
      value:step.exit_offset?.base??c.threshold,stop:i.sl,tp:i.tp,lots:i.lots,afterEntry:!!step.after,
      percent:action==="part"?String(Number(i.original_fraction)*100):"",
      managed_kind:c.managed_exit?c.kind:undefined, managed_exit:c.managed_exit,retain_broker_tp:step.retain_broker_tp});
  }
  return {spec, scale, intent:entry.intent, signal:entry.condition?.signal, capture:entry.condition?.capture, rules};
}
