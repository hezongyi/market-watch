// Exercise the same presentation decisions as the list and detail sheet without a broker.
const assert = require('node:assert/strict');
const ts = require('typescript');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync('src/mobile/trading/planPresentation.ts','utf8');
const api = {};
const status={};
vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/mobile/trading/planStatus.ts','utf8'),
  {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports:status});
vm.runInNewContext(ts.transpileModule(source, {compilerOptions:{
  module:ts.ModuleKind.CommonJS, target:ts.ScriptTarget.ES2022,
}}).outputText, {exports:api,require(name){
  if(name==='./planStatus')return status;
  if(name==='./opening'){const exports={};vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/mobile/trading/opening.ts','utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports});return exports;}
  if(name==='../displayTime')return {displayTime:String};
  assert.equal(name,'./trading');
  return {actions:{open:'入场',close:'平仓'},planPhases:{},watchPhase:()=>''};
}});
const intent={symbol:'EURUSD',action:'open',order_type:'sell'};
const step={id:'entry',intent};
const order={ticket:'123',symbol:'EURUSD',order_type:'sell',status:'position',sl:'1.11'};
const fill={step_id:step.id,payload:intent,state:'succeeded',result:{order}};
const spec={steps:[step]};
const review={orders:[order],complete:true,history:[]};
const plan={state:'approved',version:1,approved_version:1,approved_spec:spec,spec,commands:[fill],broker_review:review};
const show=patch=>api.planPresentation({...plan,...patch});
assert.equal(show({}).single,true);
assert.equal(show({}).group,'attention');
assert.equal(show({state:'expired'}).label,'管理已到期');
assert.equal(show({broker_review:undefined}).single,false);
assert.equal(show({commands:[]}).label,'待启动');
assert.equal(show({version:2}).label,'修改待批准');
assert.equal(show({commands:[fill,{...fill,state:'unknown'}]}).tone,'unknown');
assert.equal(show({commands:[fill,{...fill,state:'executing'}]}).label,'等待回执');
for (const facts of [
  {complete:false},{orders:[]},{orders:[order,order]},{unresolved_commands:['pending']},
  {protection_conflicts:{123:true}},{quantity_difference:{123:'0.01'}},
  ...[{ticket:'456'},{symbol:'GBPUSD'},{order_type:'buy'},{status:'pending'},{sl:'0'},{sl:null}]
    .map(patch=>({orders:[{...order,...patch}]})),
]) assert.equal(show({broker_review:{...review,...facts}}).tone,'review');
for (const state of ['completed','transferred','released','stopped','archived'])
  assert(!show({state}).single);
for (const steps of [[step,step],[{...step,condition:{capture:{}}}]])
  assert(!show({approved_spec:{steps}}).single);
assert.equal(show({state:'expired',approved_spec:{steps:[step,step]}}).group,'attention');
const expired={...spec,expires_at:Date.now()-1};
assert.equal(show({state:'draft',approved_version:null,spec:expired,commands:[]}).label,'草稿已过期');
assert.equal(show({state:'draft',approved_version:null,commands:[],
  spec:{...spec,expires_at:Date.now()+60_000,entry_deadline:Date.now()-1}}).label,'草稿已过期');
const stopped={...plan,state:'stopped',spec:expired,approved_spec:expired,commands:[],
  broker_review:{...review,orders:[],quantity_difference:{},protection_conflicts:{},unresolved_commands:[],unmatched_tickets:[]}};
assert.equal(api.canArchiveExpiredPlan(stopped),true);
assert.equal(api.planPresentation(stopped).group,'attention');
assert.equal(api.planPresentation(stopped).label,'结局待核对');
for(const facts of [{complete:false},{orders:[order]},{unresolved_commands:['unknown']},{unmatched_tickets:['123']}])
  assert.equal(api.canArchiveExpiredPlan({...stopped,broker_review:{...stopped.broker_review,...facts}}),false);
console.log('Single-entry receipt, expiry, unresolved command, protection and ownership checks passed.');
const guard={count:1,reference:'first',action:'modify',sl_policy:'entry_break_even_v1',trigger_price:'1.0640600000',
  condition:{source:'mt4_r_v1',kind:'at_or_above',threshold:'1'}};
const managed={group:'watching',phase:'managed',positions:2,remaining:'0.15'};
assert.equal(show({workflow:{...managed,next:[guard]}}).detail,'到 1R（1.06406） 后保本');
assert.equal(show({workflow:{...managed,next:[guard,{...guard,reference:'second',trigger_price:'1.06500'}]}}).detail,
  '2 笔分别到 1R 后保本');
const reapproval=show({workflow:{group:'processing',phase:'reapproval'}});
assert.equal(reapproval.group,'attention');
assert.equal(reapproval.label,'待重新审阅');
assert.match(reapproval.detail,/重新审阅/);
const close={count:1,reference:'first',action:'close',close_remaining:true,remaining:'0.1',
  condition:{source:'mt4_exit_v1',kind:'at_or_below',threshold:'1.04000'}};
const second={...close,reference:'second',remaining:'0.05'};
const managedSummary=(...next)=>show({workflow:{...managed,next}}).detail;
assert.equal(managedSummary(close,second),'到 1.04000 或以下，平清 2 笔，共 0.15 手');
assert.match(managedSummary(close,{...second,reason:'blocked'}),/平清 1 笔，共 0.1 手/);
assert.match(managedSummary(close,{...second,remaining:null}),/余量待核对/);
assert.match(managedSummary(guard,close),/1R/);
const active={state:"active",approved_version:1,version:1,commands:[],broker_review:undefined};
function present(phase,group,patch={},extra={}){
 return show({...active,workflow:{phase,group,positions:0,next:[],pending:0,reason_code:phase,...patch},...extra});
}
for(const [phase,label] of Object.entries({observing:"等待入场",managed:"管理持仓",queued:"指令待发送",receipt:"等待回执",pending:"已挂单"})){
 const view=present(phase,"watching",{reason_code:"QUOTE_STALE"});
 assert.equal(view.label,label);
 assert.equal(view.note,"等待有效报价");
}
for(const [phase,label] of Object.entries({reconcile:"待核对",paused:"入场已暂停",renewal:"管理已到期",rejected:"入场被拒",
 stopped:"管理已停止",candidate:"修改待批准",unmanaged:"待安排管理",reapproval:"待重新审阅",start:"待启动",
 unknown:"回执待核对",review:"待批准",unbound:"待加入持仓",quality_review:"行情待核验"})){
 assert.equal(present(phase,"processing").label,label);
}
const ongoing={positions:1,remaining:"0.08",managing:true,running:true,active_version:1,next:[guard],candidate_version:2};
assert.equal(present('candidate','processing',ongoing,{version:2}).group,'attention');
assert.equal(present('candidate','processing',ongoing,{version:2}).label,'管理持仓');
assert.equal(present('candidate','processing',{...ongoing,running:false},{version:2}).label,'修改待批准');
assert.match(api.versionNote({...active,version:2,spec,workflow:ongoing}),/v2 待批准 · v1 仍在管理/);
assert.equal(api.versionNote({...active,version:2,spec,workflow:{...ongoing,candidate_version:null}}),undefined);
assert.equal(present('receipt','watching',ongoing).label,'管理持仓');
assert.equal(present('receipt','watching',{pending:1,in_flight:['x']},{commands:[{id:'x',state:'executing',payload:{action:'cancel'}}]}).label,'已挂单');
assert.equal(present('unknown','processing',ongoing).label,'回执待核对');
assert.equal(present('reconcile','processing',{position_conflict:true}).label,'持仓待核对');
assert.equal(present('future','unexpected').group,'attention');
assert.equal(present('future','watching').label,'待核对');
assert.equal(present('observing','watching',{quality:{message:"正在补查"}}).label,'等待入场');
assert.equal(present('review','processing',{}, {state:'draft',approved_version:null,spec:{...spec,entry_draft_v1:{}}}).label,'草稿');
assert.equal(present('review','processing',{}, {state:'draft',approved_version:null,spec:expired}).label,'草稿已过期');
for(const [code,label] of Object.entries({closed:"已平仓",unfilled:"到期未成交",withdrawn:"已撤单",user_stopped:"主动停止",
 user_cancelled:"已取消",entry_refused:"券商拒绝",released:"已解除托管",transferred:"已转交",ended:"已结束"})){
 const record={outcome_code:code,quality:{message:"行情待核验"}};
 const unresolved = ["unfilled","withdrawn","entry_refused"].includes(code);
 const view = present("expired",unresolved ? "processing" : "ended",record,{state:"expired"});
 assert.equal(view.label,label);
 assert.equal(view.group,unresolved ? "attention" : "ended");
 assert.equal(status.historyLabel(record),label);
}
assert.equal(status.historyLabel({outcome:"已解除管理"}),"已解除托管");
assert.equal(status.historyLabel({outcome_code:"closed",voided:true}),"已平仓 · 已作废");
assert.equal(status.ruleLabels.succeeded,"已执行");
assert.equal(status.ruleLabels.completed,"已完成");
console.log("Workflow labels, evidence, concurrent instructions, versions and history passed.");

// Same plan across a weekend and a recovery, without manufacturing an execution.
for(const [reason,note] of [["MARKET_CLOSED","等待开市"],["QUOTE_STALE","等待有效报价"],["SPREAD_LIMIT","等待点差回落"],["observing",undefined]]){
 const result=present("observing","watching",{reason_code:reason});
 assert.equal(result.label,"等待入场");
 if(note)assert(result.note.includes(note));else assert.equal(result.note,undefined);
}
const batch={...ongoing,in_flight:["a","b","c"]};
const commands=["a","b","c"].map((id,i)=>({id,state:i===2?"accepted":"executing",payload:{action:i===2?"open":"close"}}));
const waiting=present("receipt","watching",batch,{commands});
assert.match(waiting.detail,/2 笔平仓 · 等待回执；加仓 · 指令待发送/);
assert.equal(present("unknown","processing",batch,{commands}).key,"unknown");
const daily={step_id:"a",rule_id:"ra",module:"add",action:"open",condition:{scale:{daily:"limit",fraction:"0.5"}}};
const repeat={...daily,rule_id:"rb",step_id:"b",condition:{scale:{repeat:"H4"}}};
assert.match(managedSummary(daily,repeat),/每日实体回撤.*H4 回撤反转/);
const scoped={...ongoing,next:[daily,repeat],add_rules:{ra:"pause_add"}};
const pausedRule=present("managed","watching",scoped);
assert.equal(pausedRule.detail,"H4 回撤反转收盘确认后加仓");
assert.match(pausedRule.note,/1 条加仓规则已暂停/);
const currentScale={id:"a",rule_id:"ra"};
const ongoingPlan={...active,workflow:scoped,conditions:[{step_id:"a",version:1,evidence:{status:"observing",last_result:{reason:"FILLED"}}}]};
assert.equal(api.scaleStatus(ongoingPlan,currentScale),"已暂停");
assert.equal(api.scaleStatus({...ongoingPlan,workflow:ongoing},currentScale),"等待触发");
assert.equal(api.scaleStatus({...ongoingPlan,conditions:[{step_id:"a",version:1,evidence:{status:"needs_review"}}]},currentScale),"待核对");
assert.match(managedSummary({...close,close_remaining:false,fraction:"1/3"}),/平原仓 1\/3/);
assert.match(managedSummary({...guard,condition:{managed_exit:{protection:{mode:"distance",start:"immediate",distance:"0.002"}}}}),/跟踪价差 0.002/);
assert.match(managedSummary({...close,condition:{managed_exit:{candle:{timeframe:"D1"},boundary:{basis:"trend",confirmation:"close",direction:"above"}}}}),/D1 趋势线 向上 收盘确认 · 平余仓/);
assert.match(api.versionNote({...active,version:2,spec:{...spec,entry_deadline:1},workflow:ongoing}),/草稿已过期.*仍在管理/);
assert.match(api.versionNote({...active,version:2,spec:{...spec,schema_version:2,entry_deadline:1,expires_at:null,management_end:"until_flat"},workflow:ongoing}),/待批准.*仍在管理/);
assert.equal(status.historyLabel({outcome_code:"withdrawn",withdrawal_reason:"manual"}),"已撤单 · 主动撤单");
assert.equal(status.historyLabel({outcome_code:"withdrawn",withdrawal_reason:"deadline",voided:true}),"已撤单 · 到期撤单 · 已作废");
console.log("Market recovery, scoped scale controls, mixed receipts, exit summaries and withdrawal reasons passed.");
const fixedStop = show({state:'active',workflow:{phase:'fixed_stop',group:'watching',positions:1,remaining:'0.03',protected:1,managing:false}});
assert.equal(fixedStop.group,'watch');
assert.equal(fixedStop.label,'固定止损');
assert.match(fixedStop.detail,/未设置动态管理/);
const gtc={...spec,entry_policy:{mode:'touch_v1',parts:3},expires_at:null,management_end:'until_flat'};
for (const phase of ["unstable","recovering","reconnecting"]) {
  assert.equal(present(phase,"watching",{reason_code:"QUOTE_STALE"}).label,"等待行情");
}
assert.equal(present("managed","watching",{reason_code:"MARKET_CLOSED"}).label,"等待开市");
assert.equal(present("unknown","processing",{reason_code:"QUOTE_STALE"}).key,"unknown");
const offline={phase:'reconnecting',group:'watching',reconnecting:true,touch_progress:{verified_at:12345}};
const reconnecting=show({state:'active',spec:gtc,approved_spec:gtc,workflow:offline});
assert.equal(reconnecting.group,'watch');
assert.equal(reconnecting.at,12345);
assert.equal(reconnecting.detail,'连接中断，正在重连');
assert.equal(show({workflow:offline,commands:[{...fill,state:'unknown'}]}).tone,'unknown');
assert.equal(api.draftDeadline({...plan,state:'draft',approved_version:null,spec:gtc}),Infinity);
for (const phase of ["unstable","recovering","reconnecting"]) {
  const waiting=show({state:"active",spec:gtc,approved_spec:gtc,commands:[],
    workflow:{...offline,phase,reason_code:"ANALYSIS_INPUT_PENDING"}});
  assert.equal(waiting.label,"等待行情核验");
  assert.match(waiting.detail,/尚未提交挂单/);
}
assert.equal(api.minuteWarning({}),undefined);
assert.match(api.minuteWarning({minute_backlog:{used:30,limit:1440}}), /分钟行情积压.*30\/1440/);
assert.match(api.minuteWarning({minute_backlog:{used:1440,limit:1440}}), /缓存已满/);
assert.match(show({state:"active",spec:gtc,approved_spec:gtc,
  workflow:{...offline,reason_code:"ANALYSIS_INPUT_PENDING",touch_progress:{pending:"0.05"}}}).detail,/已挂单/);

const verified = {group:"watching",phase:"managed",positions:1,managing:true,remaining:"0.08",
  freshness:"fresh",watch_reliable:true,watch_orders:[{...order,open_price:"1.11000"}],next:[]};
const marketView=(patch,phase="waiting",until=Date.now()+60000)=>api.planPresentation(
  {...plan,state:"active",workflow:{...verified,...patch}},
  {watch_health:{market:{states:{EURUSD:{phase,until}}}},snapshot:{quotes:{EURUSD:{observed_at:Date.now()-60000}}}});
assert.equal(marketView({}).label,"已平保");
assert.equal(marketView({}).market,"报价未更新");
assert.equal(marketView({phase:"fixed_stop"},"closed").market,"休市中");
assert.equal(marketView({},"closed",Date.now()-1).market,"报价未更新");
assert.equal(marketView({watch_reliable:false}).label,"管理持仓");
assert.equal(marketView({positions:2}).label,"管理持仓");
assert.equal(marketView({next:[guard]}).label,"管理持仓");
const waitingPosition=marketView({phase:"reconnecting",reason_code:"QUOTE_STALE",next:[guard]});
assert.equal(waitingPosition.label,"管理持仓");
assert.equal(waitingPosition.market,"等待行情");
assert.equal(marketView({phase:"unknown",group:"processing"}).market,undefined);

// A filled touch plan becomes a holdings-only revision. A partial fill must retain its policy.
{
  const revision = {};
  vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/mobile/trading/holdingRevision.ts','utf8'),
    {compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports:revision});
  const opening = {id:'entry',module:'entry',intent:{action:'open'}};
  const guard = {id:'guard',module:'protect',after:'entry',intent:{action:'modify',position_step:'entry'}};
  const signed = {entry_policy:{mode:'touch_v1',parts:3},steps:[opening,guard]};
  const draft = {...signed,steps:[...signed.steps]};
  revision.retireFilledEntry(draft,new Set());
  assert.equal(draft.entry_policy,signed.entry_policy);
  assert.equal(draft.steps.length,2);
  revision.retireFilledEntry(draft,new Set(['entry']));
  assert.equal(draft.entry_policy,undefined);
  assert.equal(draft.steps.length,1);
  assert.equal(draft.steps[0].after,undefined);
  assert.equal(draft.steps[0].intent.position_step,'entry');
  assert.equal(signed.steps[1].after,'entry');
  assert.equal(signed.entry_policy.parts,3);
}
