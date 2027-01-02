import { useTradingEnvironment } from "./environment";
import {useTradingSnapshot} from "./tradingSnapshots";
import { LayoutTemplate } from "lucide-react";
import { EntryGroup, EntryRow, EntrySectionHead } from "./EntryRows";
import { TemplateChoices, TemplateEditor } from "./TemplateLibrary";
import { bindRecipe, templateNeedsBinding, type RecipeBinding } from "./recipeBinding";
import type { ScaleIn } from "./ScaleInRules";
import { useState } from "react";
import { errorMessage } from "../../api";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import type { Rule } from "./PositionRules";
import { type Plan, type Recipe } from "./trading";

type Props = {accountId:string; disabled:boolean; plan?:Plan; marketSide?:string;
  targets?:{value:string;label:string}[];
  apply?(item:Recipe,rules:Rule[],scale?:ScaleIn,binding?:RecipeBinding):void};
export default function PlanTemplates({accountId,disabled,plan,apply,marketSide,targets}:Props) {
  const { trading } = useTradingEnvironment();
  const key="templates:"+accountId;
  const {store,value:preview}=useTradingSnapshot<Recipe[]>(key);
  const [items,setItems] = useState<Recipe[]>();
  const [cursor,setCursor] = useState<number|null>(null);
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState("");
  const [selected,setSelected] = useState("");
  const [binding,setBinding] = useState<{item:Recipe;slots:Record<string,string>}>();
  const current = items?.find(t=>t.template_id===selected);
  const blocked = disabled || busy;
  async function run(fn:()=>Promise<void>) {
    if (blocked) return;
    setBusy(true); setMessage("");
    try { await fn(); } catch(e) { setMessage(errorMessage(e)); }
    finally { setBusy(false); }
  }
  async function load(offset=0) {
    const loadPage=()=>trading.templates(accountId,offset);
    const page=await (store?.request(key+":"+offset,loadPage)??loadPage());
    if(!offset&&page.next_cursor==null)store?.put(key,page.items);
    setItems(old=>offset ? [...old??[],...page.items] : page.items);
    setCursor(page.next_cursor);
  }
  function reason(t:Recipe) {
    if(templateNeedsBinding(t))return targets?.length?undefined:"请先选择持仓";
    const result=bindRecipe(t,marketSide);
    return typeof result==="string"?result:undefined;
  }
  function select(t:Recipe) {
    setMessage("");
    if(!templateNeedsBinding(t)){
      const result=bindRecipe(t,marketSide);
      if(typeof result==="string"){setMessage(result);return;}
      setBinding(undefined);apply?.(t,result.rules,result.scale,result);return;
    }
    const slots:Record<string,string>={};
    t.body.slots.forEach((slot,index)=>{slots[slot]=targets?.[index]?.value??"";});
    setBinding({item:t,slots});
  }
  function close(){setSelected("");setItems(undefined);setBinding(undefined);setCursor(null);}
  const target=binding?.item;
  return <div className="plan-templates">
    {!items && busy && preview?.length ? <TemplateChoices items={preview} disabled select={()=>{}}/> : !items ? <EntryGroup><EntryRow icon={LayoutTemplate} disabled={blocked} onClick={()=>void run(()=>load())} title=
      {busy?"读取中…":plan?"保存或管理模板":"从我的模板添加"}/></EntryGroup> : plan ?
      <section className="template-library template-editor">
        <EntrySectionHead title="保存规则模板"/>
        <MobileSelect label="保存方式" value={selected} disabled={blocked}
          items={[{value:"",label:"另存为新模板"},...items.map(t=>({value:t.template_id,label:t.name+" · v"+t.version}))]}
          onChange={id=>{setSelected(id);setMessage("");}}/>
        <TemplateEditor key={selected} fixed={{accountId,plan}} item={current} online={!disabled} busy={busy} setBusy={setBusy}
          back={close} done={(saved,removed)=>{
            store?.remove(key);close();
            setMessage(removed?"模板已归档，现有计划保持不变":saved.name+" · v"+saved.version+" 已保存");
          }}/>
      </section> : <section className="template-library">
        <EntrySectionHead title="我的模板" action={<Button type="button" variant="plain" disabled={blocked} onClick={close}>取消</Button>}/>
        <TemplateChoices items={items} selected={target} disabled={blocked} reason={reason} select={select}/>
        {binding && target && <section className="manual-review template-binding">
          <EntrySectionHead title={"绑定持仓 · v"+target.version}/>
          {target.body.slots.map(slot=><MobileSelect key={slot} label={`绑定模板目标 ${slot}`} value={binding.slots[slot]??""} disabled={blocked}
            items={[{value:"",label:"请选择目标持仓"},...(targets??[])]}
            onChange={value=>setBinding(old=>old&&{...old,slots:{...old.slots,[slot]:value}})}/>)}
          <Button type="button" disabled={blocked||target.body.slots.some(slot=>!targets?.some(t=>t.value===binding.slots[slot]))}
            onClick={()=>{
              const result=bindRecipe(target,marketSide,binding.slots);
              if(typeof result==="string"){setMessage(result);return;}
              apply?.(target,result.rules,result.scale,result);setBinding(undefined);
            }}>绑定并套用模板</Button>
        </section>}
      </section>}
    {cursor!=null && <Button type="button" variant="plain" disabled={blocked} onClick={()=>void run(()=>load(cursor))}>更多模板</Button>}
    {message && <p role="status">{message}</p>}
  </div>;
}
