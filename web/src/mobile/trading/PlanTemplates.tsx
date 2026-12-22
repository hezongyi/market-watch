import { LayoutTemplate } from "lucide-react";
import { EntryGroup, EntryRow, TradingCard } from "./EntryRows";
import { templateHint } from "./TemplateLibrary";
import { bindRecipe, templateNeedsBinding, type RecipeBinding } from "./recipeBinding";
import type { ScaleIn } from "./ScaleInRules";
import { useRef, useState } from "react";
import { errorMessage } from "../../api";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { Rule } from "./PositionRules";
import { trading, type Plan, type Recipe, type Step } from "./trading";

const labels = {entry:"入场", protection:"保护", add:"加仓", exit:"平仓"};
const moduleOf = (s:Step) => s.defensive?"protection":s.module ?? ({open:"entry",cancel:"entry",modify:"protection",close:"exit"} as const)[s.intent.action];

type Props = {accountId:string; disabled:boolean; plan?:Plan; marketSide?:string;
  targets?:{value:string;label:string}[];
  apply?(item:Recipe,rules:Rule[],scale?:ScaleIn,binding?:RecipeBinding):void};
export default function PlanTemplates({accountId,disabled,plan,apply,marketSide,targets}:Props) {
  const [items,setItems] = useState<Recipe[]>();
  const [cursor,setCursor] = useState<number|null>(null);
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState("");
  const [name,setName] = useState("");
  const [selected,setSelected] = useState("");
  const [modules,setModules] = useState<string[]>([]);
  const [archive,setArchive] = useState(false);
  const [binding,setBinding] = useState<{item:Recipe;slots:Record<string,string>}>();
  const key = useRef({body:"",id:""});
  const current = items?.find(t=>t.template_id===selected);
  const choices = [...new Set(plan?.spec.steps.map(moduleOf))];
  const blocked = disabled || busy;
  async function run(fn:()=>Promise<void>) {
    if (blocked) return;
    setBusy(true); setMessage("");
    try { await fn(); } catch(e) { setMessage(errorMessage(e)); }
    finally { setBusy(false); }
  }
  async function load(offset=0) {
    const page = await trading.templates(accountId,offset);
    setItems(old=>offset ? [...old??[],...page.items] : page.items);
    setCursor(page.next_cursor);
  }
  async function save(remove:boolean) {
    if (!plan) return;
    const payload = {account_id:accountId,template_id:current?.template_id,expected_version:current?.version??0,
      ...remove ? {archive:true} : {name:name.trim(),source_plan_id:plan.id,source_version:plan.version,modules}};
    const body=JSON.stringify(payload);
    if (key.current.body!==body) key.current={body,id:crypto.randomUUID()};
    const saved=await trading.saveTemplate({...payload,idempotency_key:key.current.id});
    key.current={body:"",id:""};
    setSelected(""); setName(""); setModules([]); setArchive(false); setItems(undefined);
    setMessage(remove?"模板已归档，现有计划保持不变":saved.name+" · v"+saved.version+" 已保存");
    await load();
  }
  return <div className="plan-templates">
    {!items ? <EntryGroup><EntryRow icon={LayoutTemplate} disabled={blocked} onClick={()=>void run(()=>load())} title=
      {busy?"读取中…":plan?"保存或管理模板":"从我的模板添加"}/></EntryGroup> : plan ? <TradingCard title="保存规则模板">
      <MobileSelect label="保存方式" value={selected} disabled={blocked}
        items={[{value:"",label:"另存为新模板"},...items.map(t=>({value:t.template_id,label:t.name+" · v"+t.version}))]}
        onChange={id=>{setSelected(id);setArchive(false);setMessage("");setName(items.find(t=>t.template_id===id)?.name??"");}}/>
      <Input aria-label="模板名称" maxLength={100} value={name} disabled={blocked} placeholder="模板名称" onChange={e=>setName(e.target.value)}/>
      <div className="recipe-modules">{choices.map(m=><Button type="button" key={m} variant={modules.includes(m)?"default":"outline"}
        aria-pressed={modules.includes(m)} disabled={blocked} onClick={()=>setModules(modules.includes(m)?modules.filter(v=>v!==m):[...modules,m])}>{labels[m]}</Button>)}</div>
      <small>保存计划 v{plan.version} 的{modules.length?"所选模块":"全部模块"}。不保存票号、绝对价格、期限或风险额度。</small>
      <Button type="button" disabled={blocked||!name.trim()} onClick={()=>void run(()=>save(false))}>{current?"保存为新版本":"保存模板"}</Button>
      {current && (archive ? <div>现有计划不受影响。
        <Button type="button" variant="plain" disabled={blocked} onClick={()=>setArchive(false)}>取消</Button>
        <Button type="button" variant="outline" disabled={blocked} onClick={()=>void run(()=>save(true))}>确认归档</Button></div> :
        <Button type="button" variant="plain" disabled={blocked} onClick={()=>setArchive(true)}>归档模板</Button>)}
    </TradingCard> : <>
      {!items.length && <small>暂无模板，可从计划详情保存。</small>}
      {items.map(t=>{
        const needs=templateNeedsBinding(t);
        const bound=needs?undefined:bindRecipe(t,marketSide);
        const title=needs?(targets?.length?t.body.steps.length+" 条规则 · 绑定目标":"请先选择持仓"):typeof bound==="string"?bound:t.body.steps.length+" 条规则";
        return <div className="plan-template-choice" key={t.template_id}>
          <EntryGroup><EntryRow icon={LayoutTemplate} title={t.name+" · v"+t.version+" · "+title} hint={templateHint(t)} disabled={blocked||(needs?!targets?.length:typeof bound==="string")}
            onClick={()=>{
              if(needs){
                const initial:Record<string,string>={};
                t.body.slots.forEach((slot,index)=>{initial[slot]=targets?.[index]?.value??"";});
                setBinding({item:t,slots:initial});setMessage("");
              } else if(bound && typeof bound!=="string") apply?.(t,bound.rules,bound.scale,bound);
            }}/></EntryGroup>
          {binding?.item.template_id===t.template_id && <section className="manual-review">
            {t.body.slots.map(slot=><MobileSelect key={slot} label={`绑定模板目标 ${slot}`} value={binding.slots[slot]??""} disabled={blocked}
              items={[{value:"",label:"请选择目标持仓"},...(targets??[])]}
              onChange={value=>setBinding(old=>old&&{...old,slots:{...old.slots,[slot]:value}})}/>)}
            <Button type="button" disabled={blocked||t.body.slots.some(slot=>!binding.slots[slot])}
              onClick={()=>{
                const result=bindRecipe(t,marketSide,binding.slots);
                if(typeof result==="string"){setMessage(result);return;}
                apply?.(t,result.rules,result.scale,result);setBinding(undefined);
              }}>绑定并套用模板</Button>
          </section>}
        </div>;
      })}
    </>}
    {cursor!=null && <Button type="button" variant="plain" disabled={blocked} onClick={()=>void run(()=>load(cursor))}>更多模板</Button>}
    {message && <p role="status">{message}</p>}
  </div>;
}
