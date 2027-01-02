import { useTradingEnvironment } from "./environment";
import { useEffect, useState } from "react";
import { dateTimeInput, wallTimeCandidates } from "../../time/chartTime";
import { displayTime, displayZone } from "../displayTime";
import MobileSelect from "../MobileSelect";
import { Input } from "../components/ui/input";
import { Field, FieldLabel } from "../components/ui/field";
import { openingSummary, type OpeningChoice, type OpeningContext, type OpeningEstimate, type OpeningPolicy } from "./opening";

export function useOpeningContext(account:string,symbol:string,enabled:boolean) {
  const { trading } = useTradingEnvironment();
  const key=account+"/"+symbol;
  const [data,set]=useState<{key:string;value:OpeningContext}>();
  useEffect(()=>{
    set(undefined);
    if(!enabled||!symbol)return;
    let alive=true;
    trading.openingContext(account,symbol).then(value=>{if(alive)set({key,value});})
      .catch(()=>{if(alive)set({key,value:{status:"unknown"}});});
    return ()=>{alive=false;};
  },[key,enabled,account,symbol]);
  return enabled&&data?.key===key?data.value:undefined;
}

const labels:Record<string,string>={original:"原挂单",market:"市价上限试算",retest:"回踩单"};
const strategies:Record<string,string>={original_only:"仅按原价",chase:"允许追入",improve:"允许改善成交",retest:"等待回踩"};
const items=(values:string[])=>values.map(value=>({value,label:strategies[value]??value}));

export function OpeningReview({noRiskUnit,context,policy,stop,choice,change,estimates,disabled,dirty,tp}:{noRiskUnit?:boolean;
  context?:OpeningContext;policy?:OpeningPolicy;stop:boolean;choice:OpeningChoice;change(v:OpeningChoice):void;
  estimates?:OpeningEstimate[];disabled:boolean;dirty:boolean;tp:boolean;
}) {
  if(!policy && context?.status!=="closed")return null;
  const market=choice.strategy==="chase"||choice.strategy==="improve";
  const retest=choice.strategy==="retest"||choice.overflow==="retest";
  const types=["original_only",...(context?.market?[stop?"chase":"improve"]:[]),...(stop&&context?.retest_available!==false?["retest"]:[])];
  const ref=policy?.reference??context?.reference;
  const forecast=policy?.expected??policy?.start??context?.start;
  const number=(label:string,value:string,set:(s:string)=>void)=><Field>
    <FieldLabel>{label}</FieldLabel><Input aria-label={label} disabled={disabled} value={value}
      inputMode="decimal" autoComplete="off" onChange={e=>set(e.target.value)}/></Field>;
  return <section aria-label="开市执行策略" className="opening-review">
    <strong>开市执行策略</strong>
    <small>{forecast?"预计开市 "+displayTime(forecast,true):"预计开市时间待确认，恢复交易后开始计时"}</small>
    {ref&&<small>{ref.source==="close"?"自建收盘价 "+ref.close:"MT4 "+ref.bid+" / "+ref.ask} · {displayTime(ref.at,true)}</small>}
    {context?.reason&&!policy?<p>{context.reason}</p>:<>
      {!disabled&&context&&!context.reason&&<>
        <MobileSelect label="开市执行策略" value={choice.strategy} items={items(types)}
          onChange={v=>change({dispatch_until:choice.dispatch_until,strategy:v as OpeningChoice["strategy"],...(noRiskUnit&&["chase","improve","retest"].includes(v)?{unit:"ATR" as const,timeframe:"H4",period:14}:{unit:"R" as const}),
            ...(["chase","improve"].includes(v)?{distance:"0.2"}:v==="retest"?{maximum:"0.5"}:{})})}/>
        {context.clock&&<details>
          <summary>最晚派发时间 · {choice.dispatch_until&&choice.dispatch_until>0?displayTime(choice.dispatch_until,true):"跟随计划"}</summary>
          <Field><FieldLabel>最晚派发时间（{displayZone()}）</FieldLabel>
            <Input aria-label="最晚派发时间" type="datetime-local"
              value={choice.dispatch_until&&choice.dispatch_until>0?dateTimeInput(choice.dispatch_until,displayZone()):""}
              onChange={e=>{
                const raw=e.target.value;
                const times=wallTimeCandidates(raw,displayZone());
                change({...choice,dispatch_until:raw?(times.length===1?times[0]:-1):undefined});
              }}/>
          </Field>
          {choice.dispatch_until===-1&&<p role="alert">该时刻不存在或重复，请另选时间。</p>}
          <small>仅可提前截止。已提交的原挂单仍按原到期时间管理。</small>
        </details>}
        {!context.market&&<small>终端未验证市价偏离上限，暂不开放市价入场。</small>}
        {(market||retest)&&<>
          <div className="trading-field-pair">
            {market?number(stop?"最大追入":"最大改善",choice.distance??"",distance=>change({...choice,distance})):
              number("最大接受跳空",choice.maximum??"",maximum=>change({...choice,maximum}))}
            <Field><FieldLabel>距离单位</FieldLabel><MobileSelect label="距离单位" items={items([...(noRiskUnit?[]:["R"]),...(context.pip?["pip"]:[]),"ATR"])}
              value={choice.unit??"R"} onChange={v=>change({...choice,unit:v as OpeningChoice["unit"],
                timeframe:v==="ATR"?"H4":undefined,period:v==="ATR"?14:undefined,
                distance:market?(v==="pip"?"10":"0.2"):undefined,maximum:retest?(v==="pip"?"25":"0.5"):undefined})}/></Field>
          </div>
          {choice.unit==="ATR"&&<div className="trading-field-pair">
            <Field><FieldLabel>参考周期</FieldLabel><MobileSelect label="参考周期" value={choice.timeframe??"H4"} items={items(["H1","H4","D1"])}
              onChange={v=>change({...choice,timeframe:v as OpeningChoice["timeframe"]})}/></Field>
            {number("ATR 周期",String(choice.period||""),v=>change({...choice,period:Number(v)}))}
          </div>}
          {choice.strategy==="chase"&&context.retest_available!==false&&<>
            <MobileSelect label="超出追入范围" value={choice.overflow??"skip"}
              items={[{value:"skip",label:"超出范围放弃"},{value:"retest",label:"超出范围等待回踩"}]}
              onChange={v=>change({...choice,overflow:v as OpeningChoice["overflow"],maximum:v==="retest"?(choice.unit==="pip"?"25":"0.5"):undefined})}/>
            {retest&&number("最大接受跳空",choice.maximum??"",maximum=>change({...choice,maximum}))}
          </>}
          {tp&&number("最低收益风险比（可选）",choice.min_rr??"",v=>change({...choice,min_rr:v||undefined}))}
        </>}
      </>}
      {dirty?<p>重新核验后查看价格边界和预计手数。</p>:policy&&<>
        <p>{openingSummary(policy)}</p>
        {policy.choice.unit==="ATR"&&<small>{policy.choice.timeframe} ATR{policy.choice.period} · {policy.unit}</small>}
        {policy.clock?<small>最晚执行至 {displayTime(policy.deadline,true)}{policy.retest&&" · 回踩单最迟在本时段结束或计划截止时到期，以较早者为准"}</small>:
        <small>开市处理至 {displayTime(policy.window,true)}{policy.retest&&" · 回踩单至 "+displayTime(policy.until,true)}</small>}
        {policy.risk_reference&&<small>审批基准 · 止损 {policy.risk_reference.sl}
          {policy.risk_reference.end&&" · 收盘 "+displayTime(policy.risk_reference.end,true)}
          {" · 1R 价差 "+policy.risk}
          {Number(policy.a)>0&&" · "+(stop?"追入":"改善")+"上限 "+policy.a}
          {Number(policy.b)>0&&" · 最大跳空 "+policy.b}</small>}
        {policy.dynamic_stop&&<small>{estimates?.some(r=>r.historical)?"历史样本":"参考样本"}仅供试算，不作为执行授权。开市按实际 K 线重新核验。</small>}
        {estimates?.map(r=><small key={r.branch}>{labels[r.branch]} · {r.price}{r.sl&&" · 止损 "+r.sl} · {r.lots?`${r.lots} 手 · ${Number(r.worst_risk).toFixed(2)} USD`:policy.dynamic_stop&&!r.sl?"等待止损依据":r.unavailable?"预算或合约条件未满足":"等待风险核验"}{r.fee_usd&&"（含历史佣金估算 "+Number(r.fee_usd).toFixed(2)+" USD）"}{r.rr&&" · "+Number(r.rr).toFixed(2)+"R"}</small>)}
        <small>券商挂单可能跳空成交。成交后按实际入场价与初始止损计算 R。</small>
      </>}
    </>}
  </section>;
}
