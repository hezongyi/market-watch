import { useTradingEnvironment } from "./environment";
import { useRef, useState } from "react";
import { ArrowDownToLine, LayoutTemplate, ChevronRight } from "lucide-react";
import { ApiError, errorMessage } from "../../api";
import MobileSelect from "../MobileSelect";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { EntryCheck, EntryGroup, EntryRow, EntrySectionHead } from "./EntryRows";
import { templateNeedsBinding } from "./recipeBinding";
import { triggerNames } from "./PositionRules";
import { type Account, type Plan, type Recipe, type Step } from "./trading";
import "./template-library.css";

function describe(step:Step) {
  const {intent:i,condition:c}=step;
  const trigger=c?.source==="mt4_r_v1" && c.threshold ? c.threshold+"R" :
    (c && triggerNames[c.kind]) || (c?.scale?"按加仓策略":c?"指定价格":"");
  const action=step.portions?"平 1 份 · 共 "+step.portions+" 份":
    step.module==="add"?"加仓":i.sl_policy==="entry_break_even_v1"?"保本":
    i.action==="modify"?"调整保护":i.close_remaining?"平清余仓":
    i.original_fraction==="1/3"?"平原仓 1/3":i.original_fraction?"平原仓 "+Number(i.original_fraction)*100+"%":"按手数平仓";
  return [trigger,action].filter(Boolean).join(" ");
}

function summaries(item:Recipe) {
  return (["protection","add","exit"] as const).map(key=>item.body.steps
    .filter(step=>(step.defensive?"protection":step.module)===key).map(describe).join(" · "));
}

export function templateHint(item:Recipe) {
  const shape=item.body.steps[0]?.condition?.entry_shape;
  const label=shape && (shape.basis==="trend"?"趋势线":shape.basis==="sma20_v1"?"SMA20":shape.basis?"指定价格":"回撤捕捉");
  return [shape && [label,shape.timeframe].filter(Boolean).join(" "),...summaries(item),
    templateNeedsBinding(item) && "需绑定已有持仓"].filter(Boolean).join(" · ") || "新入场";
}

export function TemplateChoices({items,selected,manage,select,disabled,reason}:{
  items?:Recipe[]; selected?:Recipe; manage?:boolean; select(item:Recipe):void;
  disabled?:boolean; reason?(item:Recipe):string|undefined;
}) {
  return (
      <EntryGroup>
        {items?.map(item=>{
          const unavailable=manage?undefined:reason?.(item);
          return manage ?
          <EntryRow key={item.template_id} title={item.name} hint={templateHint(item)}
            end={<span className="template-edit">编辑 <ChevronRight size={16}/></span>} onClick={()=>select(item)}/> :
          <EntryRow key={item.template_id} icon={LayoutTemplate} title={item.name} hint={[templateHint(item),unavailable].filter(Boolean).join(" · ")}
            disabled={disabled||!!unavailable} selected={selected===item} end={<EntryCheck on={selected===item}/>} onClick={()=>select(item)}/>;
        })}
        {items?.length===0 && <EntryRow icon={LayoutTemplate} title="暂无可用模板" hint="可从已有计划保存规则"/>}
      </EntryGroup>
  );
}

export function TemplateList({items,selected,manage,select,open,manual}:{
  items?:Recipe[]; selected?:Recipe; manage:boolean; select(item:Recipe):void;
  open(item?:Recipe):void; manual():void;
}) {
  return <>
    <section className="trading-entry-section">
      <EntrySectionHead title={manage?"可用模板":"我的模板"} action={!manage &&
        <Button type="button" variant="plain" onClick={()=>open()}>管理模板</Button>}/>
      <TemplateChoices items={items} selected={selected} manage={manage} select={manage?open:select}/>
      {!manage && items?.length===0 && <Button variant="plain" onClick={manual}>手填新计划</Button>}
    </section>
    {!manage && selected && <section className="trading-entry-section">
      <EntrySectionHead title="将创建"/>
      <EntryGroup>
        {templateNeedsBinding(selected) ?
          <EntryRow icon={ArrowDownToLine} title="管理已有持仓" hint="请从已有持仓选择订单，再绑定模板"/> :
          <EntryRow icon={ArrowDownToLine} title="新入场" hint="重新核对本次的方向、价格和风险"/>}
        {summaries(selected).map((text,index)=><div key={index} className="template-fact">
          {["保护","加仓","平仓"][index]} · <strong>{text || "未设置"}</strong></div>)}
      </EntryGroup>
    </section>}
  </>;
}

const labels = {entry:"入场", protection:"保护", add:"加仓", exit:"平仓"};
const moduleOf = (s:Step) => s.defensive?"protection":s.module ?? ({open:"entry",cancel:"entry",modify:"protection",close:"exit"} as const)[s.intent.action];

type Source = {account:Account; fixed?:never} | {account?:never; fixed:{accountId:string; plan:Plan}};
export function TemplateEditor({account,fixed,item:initial,online,busy,setBusy,done,back}:Source & {
  item?:Recipe; online:boolean; busy:boolean; setBusy(value:boolean):void;
  done(saved:Recipe,archive:boolean):void; back():void;
}) {
  const { trading } = useTradingEnvironment();
  const [modules,setModules]=useState<string[]>([]);
  const [latest,setLatest]=useState<Recipe>();
  const [conflict,setConflict]=useState(false);
  const item=latest??initial;
  const approved=fixed?.plan.approved_spec??(fixed?.plan.version===fixed?.plan.approved_version?fixed?.plan.spec:undefined);
  const choices=[...new Set(approved?.steps.map(moduleOf))];
  const [name,setName]=useState(item?.name??"");
  const [source,setSource]=useState("");
  const [archive,setArchive]=useState(false);
  const [error,setError]=useState("");
  const attempt=useRef({body:"",key:""});
  const plans=(account?.plans??[]).filter(p=>p.approved_version && p.state!=="archived");
  const plan=fixed?.plan??plans.find(p=>p.id===source);
  const accountId=fixed?fixed.accountId:account.id;
  const canSave=!!plan?.approved_version && (!fixed || !!approved) && !!name.trim();
  async function reload(){
    if(!item || busy || !online)return;
    setBusy(true);
    try {
      let cursor=0;
      for(;;){
        const page=await trading.templates(accountId,cursor);
        const match=page.items.find(t=>t.template_id===item.template_id);
        if(match){
          setLatest(match);setConflict(false);setArchive(false);setError("");
          return;
        }
        if(page.next_cursor==null || page.next_cursor<=cursor)break;
        cursor=page.next_cursor;
      }
      setError("模板已归档或不可用，请返回模板列表。");
    }catch(e){setError(errorMessage(e));}
    finally{setBusy(false);}
  }
  async function save(remove:boolean) {
    if(busy || !online || conflict || (remove?!item:!canSave))return;
    const payload={account_id:accountId,template_id:item?.template_id,expected_version:item?.version??0,
      ...remove?{archive:true}:{name:name.trim(),source_plan_id:plan!.id,source_version:plan!.approved_version,modules}};
    const body=JSON.stringify(payload);
    if(attempt.current.body!==body)attempt.current={body,key:crypto.randomUUID()};
    setBusy(true);setError("");
    try {done(await trading.saveTemplate({...payload,idempotency_key:attempt.current.key}),remove);}
    catch(e){
      const stale=!!item && e instanceof ApiError && e.code==="VERSION_CONFLICT";
      setConflict(stale);
      setError(stale?"模板版本已变化，请重新加载后核对。输入已保留。":errorMessage(e));
    }
    finally{setBusy(false);}
  }
  return <>
    <EntryGroup>
      <label>模板名称<Input value={name} maxLength={100} disabled={busy||archive} onChange={e=>setName(e.target.value)}/></label>
      {fixed ? <>
        <div className="recipe-modules">{choices.map(m=><Button type="button" key={m} variant={modules.includes(m)?"default":"outline"}
          aria-pressed={modules.includes(m)} disabled={busy||archive} onClick={()=>setModules(modules.includes(m)?modules.filter(v=>v!==m):[...modules,m])}>{labels[m]}</Button>)}</div>
        {!fixed.plan.approved_version?<p>计划尚未批准，暂不能保存模板。</p>:!approved?<p>批准版本未载入，请重新打开计划。</p>:<p>保存已批准版本 v{fixed.plan.approved_version} 的{modules.length?"所选模块":"全部模块"}。不保存票号、绝对价格、期限或风险额度。</p>}
      </> : <>
      <label>规则来源<MobileSelect label="规则来源" placeholder="选择已批准计划" disabled={busy||archive||!plans.length}
        items={plans.map(p=>({value:p.id,label:(p.approved_spec?.title??p.spec.title)+" · v"+p.approved_version}))}
        value={source} onChange={setSource}/></label>
      <p>{plans.length?"保存所选版本的全部规则，不复制订单、绝对价格或风险额度。":"当前没有可用的已批准计划。"}</p>
      </>}
      {item && <p>{latest?"已重新加载，请核对 "+item.name+" · v":"原模板 v"}{item.version} · {templateHint(item)}</p>}
    </EntryGroup>
    {item && !archive && <Button type="button" variant="plain" disabled={busy} onClick={()=>setArchive(true)}>归档此模板</Button>}
    {archive && <p>确认归档「{item?.name}」？已创建的计划不受影响。</p>}
    {error && <p role="alert">{error}</p>}
    {conflict && <Button type="button" variant="outline" disabled={busy||!online} onClick={()=>void reload()}>重新加载模板</Button>}
    <footer className={fixed?"trading-actions":"plan-entry-actions"}>
      <Button type="button" variant="outline" disabled={busy} onClick={()=>archive?setArchive(false):back()}>取消</Button>
      <Button type="button" disabled={busy||!online||conflict||(!archive&&!canSave)} onClick={()=>void save(archive)}>
        {busy?"处理中…":archive?"确认归档":item?"保存为新版本":"保存模板"}</Button>
    </footer>
  </>;
}
