import MobileSelect from "../MobileSelect";
import { Check, Layers, Plus } from "lucide-react";
import { Button } from "../components/ui/button";
import { decimalPlaces, displayDecimal } from "./format";
import type { Account, Order, Plan } from "./trading";
import "./transfer-picker.css";

export default function TransferPicker({account, source, scopes, scope, changeScope, pool, selected, targets, target, disabled, select, choose}:{
  account:Account; source?:string; scopes:string[]; scope:string; changeScope(s:string):void; pool:Order[]; selected:Order[]; targets:Plan[]; target:string;
  disabled:boolean; select(orders:Order[]):void; choose(id:string):void;
}) {
  const rows=pool.filter(o=>source ? o.position?.manager_plan_id===source :
    !o.position?.manager_plan_id && o.symbol+" "+(o.order_type==="buy"?"多":"空")===scope);
  if(!source && !rows.length) return <div className="holding-list"><p>当前没有未托管的持仓</p></div>;
  const first=selected[0]??rows[0];
  const available=rows.filter(o=>Number(o.sl)>0 && o.symbol===first.symbol && o.order_type===first.order_type);
  const all=available.length>0 && available.every(o=>selected.includes(o));
  const mark=(on:boolean)=><span className="transfer-mark" aria-hidden="true">{on && <Check size={14}/>}</span>;
  const name=account.plans.find(p=>p.id===source)?.spec.title;
  return <div className="transfer-picker">
    {!source && <div className="transfer-scope"><span>品种与方向</span>
      <MobileSelect label="品种与方向" value={scope} disabled={disabled}
        items={scopes.map(value=>({value,label:value}))} onChange={value=>{if(value!==scope){select([]);changeScope(value);}}}/>
    </div>}
    <div className="transfer-heading"><strong>{!source ? scope+"单" : name?'来自「'+name+'」':'原计划持仓'}</strong>
      <Button variant="plain" type="button" disabled={disabled||!available.length} onClick={()=>select(all?[]:available)}>{all?'取消全选':'全选'}</Button>
    </div>
    <div className="holding-list">
      {!rows.length && <p>没有可转交的持仓</p>}
      {rows.map(o=>{
        const instrument=account.snapshot.instruments?.find(i=>i.symbol===o.symbol);
        const fmt=(v:string)=>displayDecimal(v,Math.max(decimalPlaces(instrument?.tick_size),decimalPlaces(v)));
        const on=selected.includes(o);
        const reason=!(Number(o.sl)>0)?'未设止损':selected.length&&!available.includes(o)?'品种或方向不同':'';
        return <Button variant="plain" type="button" key={o.ticket} aria-pressed={on} disabled={disabled||!!reason}
          onClick={()=>select(on?selected.filter(x=>x!==o):[...selected,o])}>
          <span>#{o.ticket} · {displayDecimal(o.lots,Math.max(2,decimalPlaces(o.lots)))} 手
            <small>入场 {fmt(o.open_price)} · 止损 {fmt(o.sl)}{reason && ' · '+reason}</small></span>{mark(on)}
        </Button>;
      })}
    </div>
    <strong>交给谁管理</strong>
    <div className="transfer-targets">
      {[...targets,null].map(p=>{
        const id=p?.id??'';
        const held=p?pool.filter(o=>o.position?.manager_plan_id===id):[];
        const lots=held.reduce((n,o)=>n+Number(o.lots),0);
        const Icon=p?Layers:Plus;
        const tf=p?.spec.steps.find(s=>s.module==='entry')?.condition;
        const hint=p?[tf?.capture?.timeframe||tf?.signal?.timeframe,'v'+p.version,held.length+' 笔',lots.toFixed(Math.max(2,...held.map(o=>decimalPlaces(o.lots))))+' 手'].filter(Boolean).join(' · '):'只管理选中持仓，不重新入场';
        return <Button key={id} variant="plain" type="button" aria-pressed={target===id} disabled={disabled||!selected.length} onClick={()=>{if(id!==target)choose(id);}}>
          <Icon size={19}/><span>{p?.spec.title??'新建管理计划'}<small>{hint}</small></span>{mark(target===id)}
        </Button>;
      })}
    </div>
    <p>仅列出同一账户、品种和方向的可用计划。每笔按完整余仓交接，{source ? "原始风险基准保持不变。" : "批准后开始托管。"}</p>
  </div>;
}
