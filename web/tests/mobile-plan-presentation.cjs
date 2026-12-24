// Exercise the same presentation decisions as the list and detail sheet without a broker.
const assert = require('node:assert/strict');
const ts = require('typescript');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync('src/mobile/trading/planPresentation.ts','utf8');
const api = {};
vm.runInNewContext(ts.transpileModule(source, {compilerOptions:{
  module:ts.ModuleKind.CommonJS, target:ts.ScriptTarget.ES2022,
}}).outputText, {exports:api,require(name){
  assert.equal(name,'./trading');
  return {actions:{open:'入场'},planPhases:{},watchPhase:()=>''};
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
assert.equal(show({commands:[]}).label,'待启用');
assert.equal(show({version:2}).label,'待批准');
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
assert.equal(api.planPresentation(stopped).detail,'无关联持仓或挂单 · 可归档');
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
assert.equal(reapproval.label,'已撤单 · 待重审');
assert.match(reapproval.detail,/重新审阅/);
const close={count:1,reference:'first',action:'close',close_remaining:true,remaining:'0.1',
  condition:{source:'mt4_exit_v1',kind:'at_or_below',threshold:'1.04000'}};
const second={...close,reference:'second',remaining:'0.05'};
const managedSummary=(...next)=>show({workflow:{...managed,next}}).detail;
assert.equal(managedSummary(close,second),'到 1.04000 或以下，平清 2 笔，共 0.15 手');
assert.match(managedSummary(close,{...second,reason:'blocked'}),/平清 1 笔，共 0.1 手/);
assert.match(managedSummary(close,{...second,remaining:null}),/余量待核对/);
assert.match(managedSummary(guard,close),/1R/);
