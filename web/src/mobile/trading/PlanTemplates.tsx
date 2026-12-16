import { useRef, useState } from "react";
import { errorMessage } from "../../api";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import type { Rule } from "./PositionRules";
import { trading, type Plan, type Recipe, type Step } from "./trading";

const labels = {entry:"入场", protection:"保护", add:"加仓", exit:"平仓"};
const moduleOf = (s:Step) => s.module ?? ({open:"entry",cancel:"entry",modify:"protection",close:"exit"} as const)[s.intent.action];

function managementRules(item:Recipe): Rule[] | undefined {
  const {slots,steps} = item.body;
  if (slots.length !== 1 || steps.length > 10) return;
  const rules:Rule[] = [];
  for (const s of steps) {
    const {intent:i,condition:c} = s;
    if (s.after || s.trigger || s.targets?.length || s.priority || !c ||
        i.position_step !== slots[0] || (s.dependency && s.dependency !== slots[0]) ||
        !["at_or_above","at_or_below"].includes(c.kind)) return;
    const unit = c.source==="mt4_r_v1" ? "r" : c.kind==="at_or_below" ? "below" : "above";
    if (unit==="r" && c.kind!=="at_or_above") return;
    const action = i.sl_policy==="entry_break_even_v1" ? "be" : i.close_remaining ? "all" : i.original_fraction ? "part" : "";
    const percent = Math.round(Number(i.original_fraction)*100);
    if (!action || (action==="part" && percent/100!==Number(i.original_fraction))) return;
    rules.push({unit,action,percent:action==="part"?String(percent):"",value:c.threshold??""});
  }
  return rules;
}

type Props = {accountId:string; disabled:boolean; plan?:Plan; apply?(item:Recipe,rules:Rule[]):void};
export default function PlanTemplates({accountId,disabled,plan,apply}:Props) {
  const [items,setItems] = useState<Recipe[]>();
  const [cursor,setCursor] = useState<number|null>(null);
  const [busy,setBusy] = useState(false);
  const [message,setMessage] = useState("");
  const [name,setName] = useState("");
  const [selected,setSelected] = useState("");
  const [modules,setModules] = useState<string[]>([]);
  const [archive,setArchive] = useState(false);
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
    {!items ? <Button type="button" variant="outline" disabled={blocked} onClick={()=>void run(()=>load())}>
      {busy?"读取中…":plan?"保存或管理模板":"从我的模板添加"}</Button> : plan ? <>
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
    </> : <>
      {!items.length && <small>暂无模板，可从计划详情保存。</small>}
      {items.map(t=>{
        const rules=managementRules(t);
        return <Button type="button" variant="outline" disabled={blocked||!rules} key={t.template_id}
          onClick={()=>rules&&apply?.(t,rules)}>{t.name} · v{t.version} · {rules?rules.length+" 条规则":"需另行绑定"}</Button>;
      })}
    </>}
    {cursor!=null && <Button type="button" variant="plain" disabled={blocked} onClick={()=>void run(()=>load(cursor))}>更多模板</Button>}
    {message && <p role="status">{message}</p>}
  </div>;
}
