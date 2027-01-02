// Built mobile app, synthetic HTTP fixtures only. No broker or Android-device claim.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { chromium, expect } = require('@playwright/test');
const dist = path.resolve(process.env.MOBILE_TRADING_DIST || 'dist'), out = process.env.MOBILE_TRADING_OUTPUT || '/tmp/mw-mobile-trading';
fs.mkdirSync(out, { recursive: true });
const chartManifestPath = path.join(dist, 'chart-assets.json');
const chartResourcesAvailable = (() => {
 try {
  const manifest = JSON.parse(fs.readFileSync(chartManifestPath, 'utf8'));
  return fs.existsSync(path.join(dist, manifest.script)) &&
    fs.existsSync(path.join(dist, manifest.libraryDirectory, 'charting_library.js'));
 } catch { return false; }
})();
const intent = { action: 'open', symbol: 'EURUSD', rule_version: 'v1', order_type: 'buy', lots: '0.12', price: '1.10010', sl: '1.09000', tp: '1.12000', max_spread: '0.00030', max_deviation: '0.00020', max_loss_usd: '200' };
const spec = { title: '模拟计划 · 原始份额与保护检查', expires_at: Date.now() + 3600000, max_account_risk_usd: '400', steps: [{ id: 'entry', intent }, { id: 'exit', after: 'entry', intent: { ...intent, action: 'close', lots: undefined, position_step: 'entry', original_fraction: '0.5' } }] };
const review = { observed_at: Date.now(), complete: true, orders: [], history: [], history_truncated: true,
  quantity_difference: { '12345678': '0.01' }, protection_conflicts: {}, unresolved_commands: [], next_steps: ['exit'] };
const plan = { broker_review: review, id: 'plan-fixture', version: 1, approved_version: null, state: 'draft', spec, approved_spec: null, digest: 'a'.repeat(64), commands: [] };
const account = { id: 'demo-fixture', display_login: '71028456', identity: { broker: 'Synthetic Demo', server: 'isolated-demo', login: '••••456', environment: 'demo', currency: 'USD' }, blockers: [], plans: [plan], snapshot: { captured_at: Date.now(), complete: true, balance: '10000', equity: '10000', free_margin: '9800', ea_online: true, broker_online: true, trading_allowed: true, instruments: [{ symbol: 'EURUSD', version: 'v1', lot_min: '0.01', lot_step: '0.010000000', tick_size:'0.000010000' }], quotes: { EURUSD: { bid: '1.09990', ask: '1.10010', observed_at: Date.now() } }, orders: [{ ticket: '12345678', symbol: 'EURUSD', order_type: 'buy', lots: '0.200000000', open_price: '1.10010', sl: '1.09000', tp: '1.12000', status: 'position', expected_order_hash: 'b'.repeat(64) }], history: [], history_truncated: true } };
if (process.env.MOBILE_DRAFT_RECOVERY) {
 plan.spec={...spec,schema_version:2,steps:[{...spec.steps[0],module:'entry'}]};
 plan.broker_review={...review,quantity_difference:{}};
}
if ((process.env.MOBILE_TRANSFER_ONLY || process.env.MOBILE_SCALE_ONLY) || process.env.MOBILE_RELEASE_ONLY) {
 const guard={id:'guard',rule_id:'guard-stable',module:'protection',after:'entry',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1'},
  intent:{action:'modify',symbol:'EURUSD',rule_version:'v1',position_step:'entry',sl_policy:'entry_break_even_v1',max_spread:'0.0003',max_deviation:'0.0002',max_loss_usd:'100'}};
 const half={...guard,id:'half',rule_id:'exit-stable',module:'exit',condition:{...guard.condition,threshold:'2'},
  intent:{...guard.intent,action:'close',sl_policy:undefined,original_fraction:'0.5'}};
 const approved={...spec,schema_version:2,steps:[{...spec.steps[0],module:'entry'},guard,half]};
 Object.assign(account.snapshot.orders[0],{sl:'1.10010',position:{position_id:'p1',manager_plan_id:plan.id,managed_version:2,
   source_plan_id:plan.id,initial_sl:'1.09000',original_lots:'0.20',generation:2}});
 Object.assign(plan,{spec:approved,approved_spec:approved,version:2,approved_version:2,state:'active',
   conditions:[{step_id:'entry',evidence:{position_id:'p1'}}],broker_review:{...review,quantity_difference:{},orders:account.snapshot.orders}});
}
if(process.env.MOBILE_OVERVIEW_ONLY){
 Object.assign(account.snapshot.orders[0],{profit:'45.00',order_type:'sell',lots:'0.10',open_price:'1.10000',sl:'1.10000'});
 Object.assign(account.snapshot.orders[0],{commission:'0',swap:'0'});
 Object.assign(account.snapshot.orders[0].position,{original_lots:'0.10',initial_sl:'1.10300'});
 account.snapshot.instruments[0].tick_value='1';
 account.snapshot.quotes.EURUSD={bid:'1.09540',ask:'1.09550',observed_at:Date.now()};
 plan.managed_positions=[{ticket:'12345678',source_plan_id:plan.id,position_id:'p1',initial_sl:'1.10300',risk_basis:'entry',original_lots:'0.10'}];
 plan.spec.title='EURUSD ↘ 空 H4 回撤做空';
 Object.assign(plan.spec.steps[0].intent,{order_type:'sell',lots:'0.10',price:'1.10000',sl:'1.10300'});
 plan.watch={status:"managing",filled:true};
 plan.rules=['guard','half'].map((step_id,i)=>({step_id,module:i?'exit':'protection',ticket:'12345678',
   label:i?'减仓':'保本',entry:'1.10000',initial_sl:'1.10300',level:i?'1.09400':'1.09700',side:'Ask',price_places:5,close_lots:i?'0.05':undefined,
   comparison:'≤',state:i?'waiting':'completed',quote:'1.09550',observed_at:Date.now(),progress_r:'1.5'}));
 if(process.env.MOBILE_GUARD_PROJECTION){
  plan.managed_positions[0].original_fill_guard={version:1,timeframe:"H1",status:"no_improvement"};
  plan.rules=plan.rules.filter(r=>r.module!=="protection");
 }
 plan.timeline=[{id:'noop',kind:'capture_protection_noop',payload:{ticket:'12345678',current_sl:'1.10300',target_sl:'1.10400'},observed_at:Date.now()},{id:'receipt',kind:'command_succeeded',payload:{},observed_at:Date.now()}];
 if(process.env.MOBILE_GUARD_PROJECTION){
  for(const confirmed of [false,true]){
   const id=confirmed?"confirmed":"pending";
   const stamp=Date.now()-(confirmed?3600000:60000);
   plan.commands.push({id,step_id:'protect-'+id,state:'succeeded',
    result:confirmed?{snapshot_confirmed_at:stamp+500}:{},payload:{action:'modify',sl:'1.10100',ticket:'12345678'}});
   plan.timeline.push({id:'guard-'+id,command_id:id,kind:'trail_triggered',observed_at:stamp,
    payload:{side:'sell',timeframe:'H1',once_at:1,bar_end:stamp,observed_at:stamp,execution_deadline:stamp+1800000,
     high:'1.10100',previous_sl:'1.10300',stop:'1.10100',atr_multiplier:null}});
  }
 }
}
if(process.env.MOBILE_VERSIONS_ONLY){
 if(process.env.MOBILE_TEMPLATE_SOURCE){
  plan.version=3;
  plan.spec={...plan.spec,steps:[plan.spec.steps[0]]};
 }
 plan.spec.idea="回撤后再破前低，捕捉第一次突破。先保护本金，延续到 2R 时平一半。";
 plan.timeline.push(...["plan_saved","plan_approved"].map((kind,i)=>({
  id:"revision-"+i,kind,observed_at:Date.now()-60000+i*1000,payload:{version:1}
 })));
}
if(process.env.MOBILE_MULTI){
 const first=account.snapshot.orders[0];
 for(const [i,origin] of ['other',null].entries()){
  const ticket=String(12345679+i);
  const position={...plan.managed_positions[0],position_id:'p'+(i+2),ticket,source_plan_id:origin,risk_basis:origin?'entry':'adoption'};
  plan.managed_positions.push(position);
  account.snapshot.orders.push({...first,ticket,position,profit:i?'10.00':'-5.00'});
 }
}
if (process.env.MOBILE_HANDOFF_ONLY) {
 account.snapshot.orders.push({...account.snapshot.orders[0],ticket:"12345679",lots:"0.10",expected_order_hash:"c".repeat(64)});
}
if(process.env.MOBILE_PLAN_LAYOUT_ONLY){
 Object.assign(account.snapshot.orders[0],{profit:'45.00',commission:'0',swap:'0',
  position:{position_id:'p1',manager_plan_id:plan.id,managed_version:1,source_plan_id:plan.id,
   initial_sl:'1.10300',original_lots:'0.10',generation:1}});
 Object.assign(plan,{approved_version:1,state:'active',approved_spec:spec,managed_positions:[
  {ticket:'12345678',source_plan_id:plan.id,position_id:'p1',initial_sl:'1.10300',risk_basis:'entry',original_lots:'0.10'}],
  broker_review:{...review,complete:true,orders:account.snapshot.orders},watch:{status:'managing',filled:true}});
}
if (process.env.MOBILE_AMENDMENT_ONLY) {
 account.exit_sources={EURUSD:{composite_id:'composite-fixture',revision_id:'revision-fixture',calendar:'ny17'}};
 account.snapshot.orders[0].lots='0.120000000';
 const original={...spec,steps:[spec.steps[0]]};
 Object.assign(plan,{approved_version:1,state:'approved',spec:original,approved_spec:original,
  commands:[{id:'fill-entry',step_id:'entry',state:'succeeded',payload:intent,result:{order:{...account.snapshot.orders[0]}}}],
  broker_review:{...review,quantity_difference:{},next_steps:[],orders:account.snapshot.orders}});
}
if(process.env.MOBILE_RENEWAL_ONLY){
 const old={...spec,schema_version:2,expires_at:Date.now()-60000,external:{p1:{ticket:'12345678'}},
   steps:[{id:'be',module:'protection',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1'},
    intent:{...intent,action:'modify',position_step:'p1',sl_policy:'entry_break_even_v1'}}]};
 Object.assign(plan,{state:'expired',commands:[],spec:old,approved_spec:old,
   workflow:{phase:'renewal',group:'processing',positions:1,remaining:'0.12',in_flight:[],pending:0,next:[]},
   conditions:[{version:1,step_id:'p1',evidence:{position_id:'kept'}}]});
}
account.capture_sources={EURUSD:{composite_id:'composite-fixture',revision_id:'revision-fixture',calendar:'ny17'}};
account.equity_risk = {year:2026, calendar_year:2026, years:[2026], real_equity:'9880', percent:'-1.2', band:'normal', paused:false};
if (process.env.MOBILE_PLAN_UI_ONLY) {
 const clean = row => ({...row, broker_review:{...review, quantity_difference:{}, protection_conflicts:{}, unresolved_commands:[], next_steps:[]}, commands:row.commands || []});
 const at = Date.parse('2026-12-12T08:00:00Z');
 const draft = clean({...plan, spec:{...spec,title:'EURUSD 审批计划'}});
 const unknownSpec={...spec,title:'USDJPY 未知回执',steps:spec.steps.map(s=>({...s,intent:{...s.intent,symbol:'USDJPY'}}))};
 const unknown = clean({...plan,id:'unknown-fixture',state:'active',approved_version:1,approved_spec:unknownSpec,spec:unknownSpec,
  supervision:{status:'unknown',reason:'unknown',last_checked_at:at-30000,last_evaluated_at:at-45000,next_action:'核对原指令结果'},
  commands:[{id:'command-unknown',step_id:'entry',state:'unknown',payload:{...intent,symbol:'USDJPY'}}],
  timeline:[
   {id:'scale-wait',kind:'scale_updated',observed_at:at-57000,payload:{status:'waiting',reason:'ANALYSIS_INPUT_PENDING'}},
   {id:'scale-fill',kind:'scale_updated',observed_at:at-55000,payload:{status:'stopped',reason:'FILLED',used_lots:'0.0100000000',
    scale_order:{ticket:'34709701',price:'1.4365900000',lots:'0.0100000000'}}},
   {id:'event-approved',kind:'plan_approved',observed_at:at-90000,payload:{}},{id:'event-unknown',kind:'command_unknown',observed_at:at-45000,command_id:'command-unknown',payload:{}}]});
 const watching = clean({...plan,id:'watching-fixture',state:'active',approved_version:1,approved_spec:spec,spec:{...spec,title:'XAUUSD 值守计划',steps:spec.steps.map(s=>({...s,intent:{...s.intent,symbol:'XAUUSD'}}))},
  supervision:{status:'watching',reason:null,last_checked_at:at-120000,last_evaluated_at:at-90000,next_action:'收盘更新挂单',input_at:at-130000,command_id:null},
  watch:{status:'pending',next:'收盘更新挂单',next_at:at+3600000}});
 const blocked = clean({...plan,id:'blocked-fixture',state:'active',approved_version:1,approved_spec:spec,
  spec:{...spec,title:'GBPUSD 值守中断'},supervision:{status:'interrupted',reason:'trading_management',last_checked_at:at-300000,last_evaluated_at:null,next_action:'等待值守进程恢复'}});
 const paused = clean({...plan,id:'paused-fixture',state:'paused_entries',approved_version:1,approved_spec:spec,spec:{...spec,title:'AUDUSD 已暂停'}});
 const ended = clean({...plan,id:'ended-fixture',state:'completed',approved_version:1,approved_spec:spec,spec:{...spec,title:'USDCAD 已完成'},
  workflow:{group:'ended',phase:'completed',outcome_code:'closed',positions:0,pending:0,in_flight:[],next:[],ended_at:at-3600000},
  timeline:[{id:'event-done',kind:'plan_completed',observed_at:at-3600000,payload:{}}]});
 const protectedPlan = clean({...watching, id:'protect-fixture',
  watch:{filled:true,next:'确认突破柱保护',next_at:at+7200000,protection_status:'sent',protection_sl:'1.09400'},
  supervision:{...watching.supervision,next_action:'确认突破柱保护'},
  timeline:[{id:'fill',kind:'broker_entry_filled',observed_at:at-180000,payload:{}}]});
 account.plans=[draft,unknown,watching,blocked,protectedPlan,paused,ended];
 for (const [i,symbol] of ['EURUSD','USDJPY','XAUUSD','GBPUSD','EURUSD','AUDUSD','USDCAD'].entries()) {
  const item=account.plans[i];
  item.spec={...item.spec,steps:item.spec.steps.map(step=>({...step,intent:{...step.intent,symbol}}))};
  if(item === protectedPlan) item.spec.title='EURUSD 保护计划';
  if(item === watching) {
   item.spec.steps[0].condition={kind:'capture',capture:{timeframe:'H4',calendar:'utc',max_chase_atr:'0.15'}};
   item.spec.steps[0].intent.order_type='sell_stop';
  }
  if(item.approved_version) item.approved_spec=item.spec;
 }
 protectedPlan.spec.steps[0].condition={kind:'capture',capture:{timeframe:'H4',calendar:'utc',max_chase_atr:'0.15'}};
 protectedPlan.spec.steps[0].intent.order_type='sell_stop';
 protectedPlan.conditions=[{step_id:'entry',version:1,evidence:{ticket:'12345678',protection_status:'done',protection_sl:'1.09400',
   breakout_bar:{source_confirmed:true,start:at-14400000,end:at,high:'1.0934'},breakout_atr:'0.002',protection_revision:36}}];
 protectedPlan.watch.protection_status='done';
 protectedPlan.timeline.push({id:'confirmed',kind:'capture_protected',observed_at:at+100,payload:{ticket:'12345678',sl:'1.09400',version:1}});
 protectedPlan.broker_review.orders=[account.snapshot.orders[0]];
 const watchingExit = {
  id:'watch-exit-a', module:'exit', condition:{kind:'at_or_below',source:'mt4_r_v1',threshold:'1.04000'},
  intent:{...intent,action:'close',lots:undefined,position_step:'entry',close_remaining:true}
 };
 const watchingExit2={...watchingExit,id:'watch-exit-b'};
 watching.spec={...watching.spec,steps:[...watching.spec.steps.filter(step=>step.id!=='exit'),watchingExit,watchingExit2]};
 if(process.env.MOBILE_SCALE_DETAIL){
   watching.spec.max_adds=2;
   watching.spec.steps.push({id:'scale',module:'add',trigger:'entry',intent:{...intent,symbol:'XAUUSD',order_type:'sell'},
     condition:{scale:{daily:'breakout',offset:'0.3',spacing:'2',stop_at:'2000',total_lots:'0.03',ladder:['0.02','0.01']}}});
   watching.managed_positions=[{position_id:'ref',ticket:'7001',manager_plan_id:watching.id}];
   watching.conditions=[{step_id:'scale',version:1,evidence:{reference:'ref',count:0,used_lots:'0',
     last_result:{reason:'SCALE_GAP',at,target:{price:'2350',sl:'2355',atr:'5',end:at,shape:{body:'1',upper:'2',lower:'3',span:'6',rising:false}}}}}];
 }
 watching.approved_spec=watching.spec;
 watching.rules=[
  {step_id:'watch-exit-a',position_id:'watch-position-a',ticket:'7001',module:'exit',label:'平仓',entry:'1.10000',level:'1.04000',side:'Ask',comparison:'≤',state:'waiting',close_lots:'0.04',price_places:5},
  {step_id:'watch-exit-b',position_id:'watch-position-b',ticket:'7002',module:'exit',label:'平仓',entry:'1.10100',level:'1.04000',side:'Ask',comparison:'≤',state:'waiting',close_lots:'0.03',price_places:5}
 ];
 watching.broker_review.next_steps=['watch-exit-a','watch-exit-b'];
 paused.broker_review.orders=[{...account.snapshot.orders[0],ticket:'3456',symbol:'AUDUSD',lots:'0.12',profit:'18.00'}];
 paused.rules=[{ticket:'3456',step_id:'exit',module:'exit',label:'减仓',level:'1.12000',side:'Bid',
   comparison:'≥',state:'waiting',quote:'1.11500',close_lots:'0.06',price_places:5}];
 account.page={next_plan_offset:20,orders_total:0,history_total:0,plans_total:26,next_order_offset:null,next_history_offset:null};
}
const errors = [], requests = [], streams = new Set();
const live = { ...account, id: 'live-fixture', display_login: '90317456', identity: { ...account.identity, environment: 'live', broker: account.identity.broker },
 enabled: false, blockers: ['ACCOUNT_DISABLED'], plans: [], snapshot: { ...account.snapshot, orders: [] } };
let monthlyFail=false;
let pnlPaged=false, pnlMismatch=false;
if(process.env.MOBILE_PAGED_PLAN){
 pnlPaged=true;
 const managed=account.snapshot.orders[0];
 account.snapshot.orders=[...Array.from({length:200},(_,i)=>({...managed,ticket:String(i+1),position:undefined})),managed];
}
let archivePnlFixture=false;
let amendmentRequest;
let dual = false, archivedVisible = false, validArchiveChart = false;
const chartId='a'.repeat(64),chartTicker='MWC:'+chartId;
let archiveRows = [], failArchivePage = 0;
if(process.env.MOBILE_OVERVIEW_ONLY && !process.env.MOBILE_MULTI){
 plan.broker_review.orders=account.snapshot.orders.filter(o=>o.position);
 const {position,...sample}=account.snapshot.orders[0];
 if(!pnlPaged) ['15.00','9.60','13.40','8.00','19.24','-13.59','-6.90'].forEach((profit,i)=>{
  account.snapshot.orders.push({...sample,ticket:String(12345690+i),profit,symbol:i===5?'XAUUSD':'EURUSD',
    lots:i%2?'0.05':'0.10',order_type:i===1?'buy':'sell'});
 });
 archiveRows=['31.40','-8.40','44.00','19.60','-14.60','22.00','22.00'].map((net,i)=>({
  id:String(i+1).padStart(64,'0'),account_id:account.id,kind:'closed',sources:['bridge'],ticket:String(4123+i),
  symbol:i===1?'XAUUSD':'EURUSD',side:i%2?'sell':'buy',lots:'0.10',net,profit:net,commission:'0',swap:'0',
  opened:'2026-12-09 10:00:00',ended:'2026-12-'+(i<2?'14':'11')+' 1'+(7-i)+':30:00',
  open_price:'1.10000',close_price:'1.10100'}));
}
const archived={...account,id:'archive-fixture',archive_first_year:2012,display_login:'71028444',identity:{broker:'NORD',server:'',login:'71028444',environment:'archived',currency:'USD'},enabled:false,blockers:['DEMO_ONLY'],plans:[],page:{orders_total:0,history_total:0,plans_total:0,next_order_offset:null,next_history_offset:null,next_plan_offset:null},snapshot:{complete:true,orders:[],history:[]}};
const archivedRecent={...archived,id:'archive-recent-fixture',archive_first_year:2020,display_login:'71028455',identity:{...archived.identity,broker:'OANDA',login:'71028455'}};
let failSave = false, failSubmit = false, hideLinkedPlan = false, submitKey, saved;
const projected = process.env.MW_TEST_PROJECTIONS === '1' || !!process.env.MOBILE_PLAN_UI_ONLY || !!process.env.MOBILE_ENTRY_DIVIDERS_ONLY || !!process.env.MOBILE_EXIT_PICKER_ONLY;
if (process.env.MOBILE_EXIT_PICKER_ONLY) account.exit_sources={EURUSD:{composite_id:'composite-fixture',revision_id:'revision-fixture',calendar:'utc0'}};
const accountsPath = projected ? '/api/trading/accounts/summary' : '/api/trading/accounts';
const connectionCaptureOverride = new Map();
let statusDetailGate;
const server = http.createServer(async (req, res) => {
 const url = new URL(req.url, 'http://localhost'); let raw = ''; for await (const c of req) raw += c;
 const json = (v, status = 200) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(v)); };
 if (url.pathname.startsWith('/api/')) requests.push({ path: url.pathname, query: {...Object.fromEntries(url.searchParams), account_ids:url.searchParams.getAll('account_ids')}, method: req.method, body: raw ? JSON.parse(raw) : undefined });
 if(process.env.MOBILE_WATCH_R6 && url.pathname.startsWith('/api/trading/validations')){
   const report={run_id:'isolated-test',mode:"quick",version:1,plan_id:plan.id,origin:'current',created_at:Date.now(),
     status:'completed',check:{symbol:'EURUSD',timeframe:'H1',blockers:['MARKET_CLOSED'],checked_at:Date.now(),market_open:false},assumptions:['固定起始点差'],verdict:'passed',
     cases:[{code:'Q04',title:'固定止损',outcome:'passed',reason:'已核对平仓'}]};
   if(req.method==='POST')return json({...report,cases:undefined,status:'queued',verdict:undefined},202);
   if(url.pathname.endsWith('/validations'))return json({items:[report]});
   const now=Math.floor(Date.now()/3600000)*3600000;
   const bars=Array.from({length:40},(_,i)=>({start:now-(40-i)*3600000,end:now-(39-i)*3600000,open:'1.1000',high:'1.1020',low:'1.0980',close:'1.1001',source_confirmed:true,complete:true}));
   const chart={frame:'H1',start:now,bars,digits:5,points:[{start:bars[24].start,price:'1.1001',field:'price'},{start:bars[38].start,price:'1.1010',field:'price'}]};
   const order={ticket:'virtual-1',lots:'0.01',status:'position',sl:'1.0980',tp:'1.1020',open_price:'1.1010'};
   return json({...report,chart,evidence:[{at:now,quote:{bid:'1.1009',ask:'1.1010'},state:'active',orders:[order],actions:[]},
     {at:now+3000,quote:{bid:'1.0980',ask:'1.0981'},state:'completed',orders:[{...order,status:'closed',close_price:'1.0980'}],actions:[]}]});
 }
 if(url.pathname==='/api/trading/requests/lookup'){
  const found=!!amendmentRequest && !process.env.MOBILE_AMENDMENT_CONFLICT;
  if(amendmentRequest)assert.deepEqual(JSON.parse(raw),JSON.parse(amendmentRequest));
  return json({found,plan_id:found?plan.id:undefined});
 }
 if(process.env.MOBILE_TEMPLATE_SOURCE && url.pathname==='/api/trading/templates'){
   if(!raw)return json({items:[],next_cursor:null});
   const saved=JSON.parse(raw);
   assert.equal(saved.source_version,2);
   assert.deepEqual(saved.modules,['protection']);
   return json({name:saved.name,template_id:'saved',version:1});
 }
 if(process.env.MOBILE_SCALE_DETAIL && url.pathname==='/api/trading/scale/estimate')
   return json({as_of:Date.now(),assumed:false,distance:'5',bid:'2352',ask:'2352.2',atr:'5',timeframe:'D1',bar_end:Date.now()-86400000,
    pending_risk:'0',available_risk:'8',allocation:{reachable:'0.03'},current:{floating:'12',stopped:'-10',risk:'10',giveback:'7'},reason:'GROUP_RISK_LIMIT',
    rows:[{price:'2350',sl:'2355',lots:'0.02',before:{giveback:'7'},after:{lots:'0.12',average:'2351',giveback:'17',risk:'20',after:'-5',stopped:'-20'},remaining:'-2'}]});
 if (url.pathname === '/api/session') return json({ csrf: 'test', subject: 'admin' });
 if (url.pathname === '/api/health') return json({ version: 'fixture', ntfy_configured: false, delivery_enabled: false });
 if (process.env.MOBILE_PLAN_UI_ONLY && url.pathname === '/api/trading/plans' && req.method === 'GET') {
  const offset=Number(url.searchParams.get('plan_offset')||0);
  const plans=offset===0 ? account.plans.slice(0,20) : account.plans.slice(offset);
  if(offset===20&&account.page?.next_plan_offset!=null){
   plans.push({...account.plans[0],id:'later',spec:{...spec,title:'第二页'}});
  }
  return json({account_id:account.id,plans,page:{...account.page,next_plan_offset:offset===0?account.page?.next_plan_offset:null}});
 }
 if (process.env.MOBILE_PLAN_UI_ONLY && url.pathname === '/api/trading/state' && url.searchParams.get('plan_offset')==='20')
  return json({...account,plans:[account.plans[0],{...account.plans[0],id:'later',spec:{...spec,title:'第二页'}}],page:{...account.page,next_plan_offset:null}});
 if (projected && [accountsPath, '/api/trading/overview', '/api/trading/state'].includes(url.pathname) && !(pnlPaged && url.pathname.endsWith('/state'))) {
  const items = [{...account, plans:account.plans.filter(p=>!hideLinkedPlan || p.id!==plan.id)}, ...(dual?[live]:[]), ...(archivedVisible?[archived, archivedRecent]:[])];
  const summary = ({id, identity, enabled, display_login, archive_first_year, blockers, snapshot, capture_sources}) => ({
   id, identity, enabled, display_login, archive_first_year, observed_at:connectionCaptureOverride.get(id) ?? Date.now(), blockers, plans:[], capture_sources,
   snapshot:{orders:[], captured_at:connectionCaptureOverride.get(id) ?? Date.now(), complete:snapshot.complete, ea_online:snapshot.ea_online,
    broker_online:snapshot.broker_online, trading_allowed:snapshot.trading_allowed}
  });
  if (url.pathname === accountsPath) return json({items:items.map(summary)});
  const item = items.find(a=>a.id===url.searchParams.get('account_id'));
  if (!item) return json({},403);
  if (url.pathname === '/api/trading/state' && process.env.MOBILE_PLAN_UI_ONLY) {
   const observed_at = connectionCaptureOverride.get(item.id) ?? Date.now();
   return json({...item, observed_at, snapshot:{...item.snapshot, captured_at:observed_at},
    plans:item.plans.map(({broker_review,timeline,...summary})=>summary)});
  }
  if (url.pathname === '/api/trading/state') return json(item);
  const base = summary(item);
  const {equity,balance,free_margin} = item.snapshot;
  return json({...base, equity_risk:item.equity_risk, snapshot:{...base.snapshot,equity,balance,free_margin}});
 }
 if(url.pathname==='/api/trading/state' && pnlPaged){
  const offset=Number(url.searchParams.get('order_offset')||0);
  const newer=process.env.MOBILE_PAGED_PLAN && url.searchParams.has('order_offset');
  return json({...account,observed_at:newer?(account.observed_at??0)+1:account.observed_at,generation:pnlMismatch&&offset?2:1,
    snapshot:{...account.snapshot,orders:account.snapshot.orders.slice(offset,offset+200)},page:{orders_total:201,next_order_offset:offset?null:200}});
 }
 if (url.pathname === '/api/trading/accounts' && pnlPaged) return json({items:[{...account,generation:1,snapshot:{...account.snapshot,captured_at:connectionCaptureOverride.get(account.id) ?? account.snapshot.captured_at ?? Date.now(),orders:account.snapshot.orders.slice(0,200)},page:{orders_total:201,next_order_offset:200}},live]});
 if (url.pathname === '/api/trading/accounts') return json({ items: [{ ...account, observed_at:connectionCaptureOverride.get(account.id) ?? Date.now(), snapshot:{...account.snapshot,captured_at:connectionCaptureOverride.get(account.id) ?? Date.now(),quotes:Object.fromEntries(Object.entries(account.snapshot.quotes).map(([symbol,quote])=>[symbol,{...quote,observed_at:Date.now()}]))}, plans: account.plans.filter(p => !hideLinkedPlan || p.id !== plan.id).map(({broker_review, ...row}) => row) }, ...(dual ? [{...live,observed_at:connectionCaptureOverride.get(live.id) ?? Date.now(),snapshot:{...live.snapshot,captured_at:connectionCaptureOverride.get(live.id) ?? Date.now(),quotes:Object.fromEntries(Object.entries(live.snapshot.quotes).map(([symbol,quote])=>[symbol,{...quote,observed_at:Date.now()}]))}}] : []), ...(archivedVisible ? [archived, archivedRecent] : [])] });
 if (url.pathname === '/api/trading/equity/monthly') {
  if(monthlyFail)return json({detail:'test failure'},503);
  const id=url.searchParams.get('account_id'),a=id===live.id?live:id===archived.id?archived:account;
  const year=Number(url.searchParams.get('year')||(id===archived.id?2024:2026));
  const values=[1000,-600,860,420,-310,740,180,-520,390,610,-240,125.5];
  return json({year,years:[2026,2025,2024],currency:a.identity.currency,time_basis:id===archived.id?'broker_native':'utc',as_of:Date.UTC(2026,11,11),months:values.map((v,i)=>({month:i+1,future:false,equity:id===archived.id?null:year===2024&&i<2?null:String(id===live.id?-10:v),realized:String(i===0?0:i===1?400:Math.round(v*.8)),estimated:year===2024,reason:'缺少月初或月末权益估值',source_pl:id===archived.id,count:1,unknown_count:0,as_of:Date.UTC(year,i+1,1)}))});
 }
 if (url.pathname === '/api/trading/equity/monthly/orders') return json({items:[
  {id:'e'.repeat(64),ticket:'second-cross-month',symbol:'EURUSD',kind:'closed',side:'sell',lots:'0.01',opened:'2026-01-21 08:17:00',ended:'2026-03-01 23:57:00',profit:'862',net:'860',commission:'-2',swap:'0',sources:['bridge']},
  {id:'d'.repeat(64),ticket:'cross-month',symbol:'EURUSD',kind:'closed',side:'buy',lots:'0.02',opened:'2026-01-08 10:00:00',ended:'2026-02-18 10:00:00',profit:'410',net:'400',commission:'-8',swap:'-2',sources:['bridge']}],next_cursor:null});
 if (url.pathname === '/api/trading/equity/history') {
  assert.equal(url.searchParams.get('granularity'), 'day');
  if (url.searchParams.get('account_id') === archived.id) {
   const start=Date.UTC(2020,0,1),day=86400000;
   return json({series:'realized_pl',start,end:start+2*day,years:[2020],fees:'source_pl',currency:null,items:[
    {day:start,as_of:start,source:'workbook',realized_pl:'-4',equity:null,real_equity:null},
    {day:start+day,as_of:start+day,source:'workbook',realized_pl:'6',equity:null,real_equity:null},
    {day:start+2*day,as_of:start+2*day,source:'workbook',realized_pl:'2',equity:null,real_equity:null}]});
  }
  const day = 86400000, prior = url.searchParams.get('year') === '2025';
  const start = Date.UTC(prior ? 2025 : 2026, 10, 1);
  const firstDay = prior ? 0 : -6;
  const items = Array.from({length: prior ? 3 : 9}, (_, index) => {
   const dayStart = start + (firstDay + index) * day;
   const observed = !prior && index >= 7;
   return {day:dayStart, as_of:dayStart + (observed ? day / 2 : day), source:observed ? 'observed' : 'estimated',
    equity:'10000', real_equity:prior && index === 1 ? null : String(9880 + index),
    reason:prior && index === 1 ? '缺少止损' : null};
  });
  return json({start, end:start+2*day, years:[2026,2025], items});
 }
 if (url.pathname === '/api/trading/archive/symbols') {
  const group=url.searchParams.get('group');
  if(url.searchParams.get('start')==='2025-01-01') return json({items:[]});
  return json({items: group==='pending_history'?['USDCAD']:group==='cash'?[]:['EURUSD']});
 }
 if (url.pathname === '/api/trading/archive/pnl') {
  if(process.env.MOBILE_OVERVIEW_ONLY&&url.searchParams.get('daily')==='true')
   return json({daily:{'2026-12-14':'23','2026-12-11':'93'},total:'116',closed_count:7,source_pl_count:0,unknown_count:0,unresolved_time_count:0});
  if (!archivePnlFixture) return json({eligible:true,group:'closed',time_basis:'broker_native',total:'0',gain:'0',loss:'0',closed_count:0,unknown_count:0,source_pl_count:0,unresolved_time_count:0,items:[]});
  const accountId=url.searchParams.get('account_id'), group=url.searchParams.get('group');
  const rows=accountId===archived.id?[
   {symbol:'EURUSD',net:'4',closed_count:1,gain_count:1,loss_count:0,unknown_count:0,source_pl_count:1},
  ]:archiveRows.filter(o=>o.kind==='closed'
   &&(!url.searchParams.get('symbol')||o.symbol===url.searchParams.get('symbol'))
   &&(!url.searchParams.get('start')||o.ended>=url.searchParams.get('start'))
   &&(!url.searchParams.get('end')||o.ended<url.searchParams.get('end')));
  const total=rows.reduce((sum,row)=>sum+Number(row.net??row.profit??0),0);
  const items=accountId===archived.id?rows:[...new Set(rows.map(row=>row.symbol))].map(symbol=>{
   const matching=rows.filter(row=>row.symbol===symbol),values=matching.map(row=>row.net==null&&row.profit==null?null:Number(row.net??row.profit));
   return {symbol,net:String(values.reduce((sum,value)=>sum+(value??0),0)),closed_count:matching.length,
    gain_count:values.filter(value=>value>0).length,loss_count:values.filter(value=>value<0).length,
    unknown_count:values.filter(value=>value==null).length,source_pl_count:0};
  });
  const known=rows.filter(row=>row.net!=null||row.profit!=null).map(row=>Number(row.net??row.profit));
  return json({eligible:group==='closed',group,time_basis:'broker_native',total:String(known.reduce((a,b)=>a+b,0)),
   gain:String(known.filter(value=>value>0).reduce((a,b)=>a+b,0)),loss:String(known.filter(value=>value<0).reduce((a,b)=>a+b,0)),
   closed_count:rows.length,unknown_count:rows.length-known.length,source_pl_count:0,unresolved_time_count:0,items});
 }
 if (url.pathname === '/api/trading/archive/orders') {
  const accountId=url.searchParams.get('account_id'), group=url.searchParams.get('group');
  const historical=[{id:'a'.repeat(64),account_id:archived.id,account_source:{broker:'NORD',login:archived.display_login},ticket:'23',kind:'closed',side:'buy',symbol:'EURUSD',lots:'0.01',opened:'2020-01-01 00:00:00',ended:'2020-01-02 00:00:00',open_price:'1.1',close_price:'1.2',profit:'4',currency:null,sources:['workbook'],chart:{reason:'券商时区待核实，无法精确标注成交'}}];
  const combined=[...historical,{...historical[0],id:'9'.repeat(64),account_id:archivedRecent.id,account_source:{broker:'OANDA',login:archivedRecent.display_login},ticket:'24',symbol:'XAUUSD',profit:'6',net:'6'}];
  const items=url.searchParams.getAll('account_ids').length>1?combined:accountId===archived.id?historical:accountId===account.id?archiveRows:[];
  const filtered=items.filter(o=>(group==='closed'?o.kind==='closed':group==='pending_history'?['cancelled','ended_pending'].includes(o.kind):o.kind==='cash')
   &&(!url.searchParams.get('symbol')||o.symbol===url.searchParams.get('symbol'))
   &&(!url.searchParams.get('start')||o.ended>=url.searchParams.get('start'))
   &&(!url.searchParams.get('end')||o.ended<url.searchParams.get('end')));
  const offset=Number(url.searchParams.get('cursor')||0);
  if(offset&&failArchivePage){failArchivePage--;return json({detail:'模拟分页失败'},503);}
  return json({items:filtered.slice(offset,offset+50),next_cursor:filtered.length>offset+50?String(offset+50):null});
 }
 if (url.pathname === '/api/trading/history/plans') {
  if (url.searchParams.get('account_id') !== account.id) return json({detail:'account mismatch'},403);
   const linkedPlan={plan_id:plan.id,state:'active',title:'EURUSD 审批计划',started:'2026-02-01 10:00:00',ended:'2026-02-03 10:00:00',symbol:'EURUSD',order_count:3,net:'97.00',net_complete:true,orders:[
    {id:'c'.repeat(64),account_id:account.id,kind:'closed',sources:['bridge'],ticket:'41',symbol:'EURUSD',side:'buy',lots:'0.05',opened:'2026-02-01 10:00:00',ended:'2026-02-02 10:00:00',profit:'30',net:'29.0000000000',net_complete:true,commission:'-1',swap:'0',position_id:'first',open_price:'1.10010',close_price:'1.10100'},
    {id:'d'.repeat(64),account_id:account.id,kind:'closed',sources:['bridge'],ticket:'42',symbol:'EURUSD',side:'buy',lots:'0.05',opened:'2026-02-01 10:00:00',ended:'2026-02-03 09:00:00',profit:'45',net:'44.0000000000',net_complete:true,commission:'-1',swap:'0',position_id:'first',open_price:'1.10010',close_price:'1.10200'},
    {id:'9'.repeat(64),account_id:account.id,kind:'closed',sources:['bridge'],ticket:'43',symbol:'EURUSD',side:'buy',lots:'0.05',opened:'2026-02-02 09:00:00',ended:'2026-02-03 10:00:00',profit:'25',net:'24.0000000000',net_complete:true,commission:'-1',swap:'0',position_id:'second',open_price:'1.09600',close_price:'1.09800'}]};
   const stressPlan={...linkedPlan,plan_id:'plan-second',title:'EURUSD 审批计划 · 超长标题金额与费用压力检查示例',
    order_count:1,net:'88888888888888888888.8888888888',net_complete:true,positions:[],
    orders:[{...linkedPlan.orders[0],id:'8'.repeat(64),ticket:'99',lots:'0.01',profit:'88888888888888888888.88',net:'88888888888888888888.8800000000',net_complete:true,commission:'0'}]};
   const cursor=Number(url.searchParams.get('cursor')||0);
   if(url.searchParams.get('limit')==='100'){
    const done={...linkedPlan,plan_id:'ended-fixture',state:'completed',title:'USDCAD 已完成',symbol:'USDCAD',net:'8.00',net_complete:true,order_count:2,
      positions:[],orders:linkedPlan.orders.slice(0,2).map((o,i)=>({...o,id:(i?'e':'f').repeat(64),ticket:'41',symbol:'USDCAD',lots:'0.01',profit:i?'4':'6',net:i?'3.0000000000':'5.0000000000',position_id:undefined}))};
    return json({items:cursor?[done]:[linkedPlan],next_cursor:cursor?null:100});
   }
   Object.assign(linkedPlan,{positions:[
    {position_id:'first',source_plan_id:plan.id,original_lots:'0.10',entry:'1.10010',initial_sl:'1.09000',risk_basis:'entry',lots_basis:'entry',
     tickets:[{ticket:'41',opened:'2026-02-01 10:00:00'},{ticket:'42',previous_ticket:'41',opened:'2026-02-02 11:00:00'}],
     assignments:[{plan_id:plan.id,version:1,generation:1,started_at:Date.UTC(2026,1,1,10),ended_at:null}],
     protections:[{command_id:'protect01',sl:'1.10010',confirmed_at:Date.UTC(2026,1,1,11)}]},
    {position_id:'second',source_plan_id:'linked-add-plan',original_lots:'0.05',entry:'1.09600',initial_sl:'1.09800',risk_basis:'entry',lots_basis:'entry',
     tickets:[{ticket:'43',opened:'2026-02-02 09:00:00'}],
     assignments:[{plan_id:'linked-add-plan',version:1,generation:1,started_at:Date.UTC(2026,1,1,12),ended_at:null}],
     protections:[]}]});
   linkedPlan.positions[0].tickets[1].opened='2026-02-02 11:00:00';
   const unfilledPlan={...linkedPlan,plan_id:'unfilled-fixture',state:'archived',title:'USDJPY 未触发计划',symbol:'USDJPY',order_count:0,net:null,net_complete:false,
    outcome:'未触发 · 到期结束',traded:false,started:'2026-02-01 10:00:00',ended:'2026-02-03 10:00:00',orders:[]};
   return json({items:cursor?[{...linkedPlan,outcome:'已完成核对'},stressPlan,unfilledPlan]:[linkedPlan],net_complete:true,net:'97.00',realized_count:3,next_cursor:cursor?null:20,coverage:{closed_orders:3,linked_orders:3,unlinked_orders:0,ambiguous_orders:0,plans_with_linked_orders:1},time_basis:'broker_native',summary_scope:'linked_orders_only'});
 }
 if (url.pathname === '/api/trading/archive/detail') {
  if(['c','d','e','9'].some(letter=>url.searchParams.get('id')===letter.repeat(64)))return json({
    id:url.searchParams.get('id'),account_id:account.id,ticket:url.searchParams.get('id')==='9'.repeat(64)?'43':url.searchParams.get('id').startsWith('d')?'42':'41',kind:'closed',sources:['bridge'],
    symbol:url.searchParams.get('id').startsWith('e')?'USDCAD':'EURUSD',side:'buy',lots:'0.05',net:'3',
    chart:{symbol:chartTicker,source:'composite',open_ms:Math.floor(Date.now()/3600000)*3600000-5*3600000,close_ms:Math.floor(Date.now()/3600000)*3600000-3*3600000},
    open_price:'1.10010',close_price:'1.10090',sl:'1.10010'});
  if(url.searchParams.get('id')==='f'.repeat(64))return json({id:'f'.repeat(64),account_id:account.id,ticket:'41',kind:'closed',symbol:'USDCAD',sources:['bridge'],net:'5',chart:url.searchParams.get('replay_zone')==='UTC'&&url.searchParams.get('replay_source')==='two'?{reason:'无可用确认柱'}:{needs_zone:true,options:[{id:'one',label:'行情一'},{id:'two',label:'行情二'}],reason:'成交图表时区待核对'}});
  const id=url.searchParams.get('id'), row=[...archiveRows,{id:'a'.repeat(64),account_id:archived.id,ticket:'23',kind:'closed',side:'buy',symbol:'EURUSD',lots:'0.01',opened:'2020-01-01 00:00:00',ended:'2020-01-02 00:00:00',open_price:'1.1',close_price:'1.2',profit:'4',sources:['workbook'],chart:{reason:'券商时区待核实，无法精确标注成交'}}].find(o=>o.id===id);
  return json({...row,...(validArchiveChart?{chart:{symbol:chartTicker,source:'composite',open_ms:Math.floor(Date.now()/3600000)*3600000-5*3600000,close_ms:Math.floor(Date.now()/3600000)*3600000-3*3600000},open_price:'1.10010',close_price:'1.10090',sl:'1.09950'}:{}),evidence:[]});
 }
 if (url.pathname === '/api/trading/execution') {
  const q = JSON.parse(raw);
  if (q.account_id !== live.id || q.environment !== 'live') return json({}, 409);
  live.enabled = q.enabled; live.blockers = q.enabled ? [] : ['ACCOUNT_DISABLED'];
  return json(live);
 }
 if (process.env.MOBILE_RELEASE_ONLY){
  if(url.pathname==='/api/trading/plans/plan-fixture/release/preview')
    return json({version:2,digest:plan.digest,review_digest:'d'.repeat(64),items:[{...account.snapshot.orders[0],position_id:'p1',
      rules:[{step_id:'half',module:'exit',side:'Bid',comparison:'≥',level:'1.12030'}]}]});
  if(url.pathname==='/api/trading/plans/plan-fixture/release'){
    const q=JSON.parse(raw);
    assert.equal(q.review_digest,'d'.repeat(64));
    assert.equal(q.version,2);
    plan.state='released';
    return json(plan);
  }
 }
 if (process.env.MOBILE_DRAFT_RECOVERY && req.method==='POST') {
  const body=JSON.parse(raw);
  if(url.pathname==='/api/trading/preview')return json({issues:['DEVIATION_LIMIT']});
  if(url.pathname==='/api/trading/plans/plan-fixture/refresh-entry'){
   assert.equal(body.version,1);
   assert.equal(body.account_id,account.id);
   assert.ok(body.idempotency_key);
   plan.spec.steps[0].intent={...intent,price:'1.10510',sl:'1.09500',tp:'1.12500'};
   Object.assign(plan,{version:2,digest:'e'.repeat(64)});
   return json(plan);
  }
  if(url.pathname==='/api/trading/control'){
   assert.equal(body.version,2);
   assert.equal(body.control,'archive');
   plan.state='archived';
   return json(plan);
  }
 }
 if ((process.env.MOBILE_TRANSFER_ONLY || process.env.MOBILE_SCALE_ONLY)) {
  if(url.pathname==='/api/trading/plans') {
   const body=JSON.parse(raw);
   const alias=Object.keys(body.spec.positions)[0];
   assert.deepEqual(body.spec.takeover[alias],{plan_id:plan.id,version:2,generation:2});
   assert.equal(body.spec.positions[alias],'p1');
   if(process.env.MOBILE_SCALE_ONLY) {
    const [,,add,flat]=body.spec.steps;
    assert.equal(add.trigger,alias);
    assert.equal(add.requires_break_even,true);
    assert.equal(add.intent.lots,'0.05');
    assert.equal(add.intent.sl,'1.102');
    assert.equal(body.spec.group_budget_usd,'80');
    assert.deepEqual(flat.targets,[alias,add.id]);
    assert.equal(flat.condition.threshold,'3');
   } else {
    const added=body.spec.steps[2].intent;
    assert.equal(body.spec.max_account_risk_usd,'400');
    assert.deepEqual([added.max_spread,added.max_deviation,added.max_loss_usd],['0.0003','0.0002','100']);
   }
   assert.deepEqual(body.spec.steps.slice(0,2).map(s=>s.rule_id),['guard-stable','exit-stable']);
   assert(body.spec.steps.slice(0,2).every(s=>s.intent.position_step===alias && !s.after));
   account.plans.push({...plan,id:'target',state:'draft',version:1,spec:body.spec,approved_version:null,approved_spec:null});
   return json(account.plans.at(-1));
  }
  if(url.pathname==='/api/trading/preview'){
   const saved=account.plans.at(-1);
   const alias=Object.keys(saved.spec.positions)[0];
   return json({issues:[],version:1,approved_version:null,digest:saved.digest,review_digest:'d'.repeat(64),immediate:[],
    holdings:{[alias]:{...account.snapshot.orders[0],prior:process.env.MOBILE_SCALE_ONLY?[]:[{step_id:'shared',module:'exit',state:'removed',group_exit:true}],basis:'entry',initial_sl:'1.09000',entry:'1.10010',from_plan:plan.id}},
    steps:saved.spec.steps.map((s,i)=>({module:s.module,alias,step_id:s.id,side:'Bid',comparison:'≥',level:i?'1.12030':'1.11020',
      lots:i===2?'0.05':i?'0.10':undefined,change:i>1?'added':'kept',state:i?'waiting':'completed',
      ...(i===2?{stop:'1.102',worst_risk:'57',group_risk:'0',account_risk:'0',available:'80',requires_break_even:true}:{}),
      ...(i===3?{targets:[{ticket:'12345678',lots:'0.20'},{future:true}]}:{})}))});
  }
  if(url.pathname==='/api/trading/plans/target/apply'){
   const saved=account.plans.at(-1);
   Object.assign(saved,{state:'active',approved_version:1,approved_spec:saved.spec});
   plan.state='transferred';
   return json(saved);
  }
 }
 if(process.env.MOBILE_INITIAL_ONLY){
  if(url.pathname==='/api/trading/templates'){
   const condition=threshold=>({kind:'at_or_above',source:'mt4_r_v1',threshold});
   return json({next_cursor:null,items:[{template_id:'combo',version:2,name:'组合示例',body:{slots:[],steps:[
    {id:'r1',module:'entry',intent:{action:'open',order_type:'buy'},condition:{kind:'immediate'}},
    {id:'r2',module:'protection',after:'r1',intent:{action:'modify',position_step:'r1',sl_policy:'entry_break_even_v1'},condition:condition('1')},
    {id:'r3',module:'add',trigger:'r1',requires_break_even:true,intent:{action:'open',order_type:'buy'},condition:condition('1.3')},
    {id:'r4',module:'exit',trigger:'r1',targets:['r1','r3'],intent:{action:'close',position_step:'r1',close_remaining:true},condition:condition('3')}
   ]}}]});
  }
  if(url.pathname==='/api/trading/plans'){
   const body=JSON.parse(raw);
   assert.deepEqual(body.spec.steps.map(s=>s.module),['entry','protection','add','exit']);
   if(process.env.MOBILE_COMBO_TEMPLATE){
    assert.equal(body.spec.steps[1].after,'entry');
    assert.deepEqual(body.spec.template_source,{template_id:'combo',version:2,instances:[body.spec.steps.map(s=>s.id)]});
   }
   assert.equal(body.spec.steps[2].trigger,'entry');
   assert.equal(body.spec.steps[2].intent.sl,'1.102');
   assert.deepEqual(body.spec.steps[3].targets,['entry',body.spec.steps[2].id]);
   plan.spec=body.spec;
   return json(plan);
  }
  if(url.pathname==='/api/trading/preview')return json({issues:[],version:1,digest:plan.digest,review_digest:'d'.repeat(64),immediate:['entry'],steps:[]});
  if(url.pathname==='/api/trading/plans/plan-fixture/apply'){
   const body=JSON.parse(raw);
   if(requests.filter(r=>r.path.endsWith('/apply')).length===1)return json({detail:'lost response'},504);
   assert.equal(body.confirm_entry,true);
   assert.equal(body.approved_version,0);
   assert.equal(body.review_digest,'d'.repeat(64));
   return json({...plan,state:'active',approved_version:1,commands:[{id:'one',step_id:'entry'}]});
  }
 }
 if (process.env.MOBILE_HANDOFF_ONLY) {
  if(url.pathname==='/api/trading/templates'){
   assert.equal(url.searchParams.get('account_id'),account.id);
   if(process.env.MOBILE_ADD_TEMPLATE_ONLY) return json({next_cursor:null,items:[{template_id:'add',version:1,name:'加仓示例',
     body:{slots:['holding1'],steps:[{id:'rule1',module:'add',trigger:'holding1',requires_break_even:true,
       intent:{action:'open',order_type:'buy',sizing:'fixed_lots_v1'},condition:{kind:'at_or_above',source:'mt4_exit_v1'}}]}}]});
   if(process.env.MOBILE_CROSS_TEMPLATE_ONLY) return json({next_cursor:null,items:[{template_id:'cross',version:1,name:'跨目标示例',
     body:{slots:['holding1','holding2'],steps:[
       {id:'rule1',module:'protection',intent:{action:'modify',position_step:'holding1',sl_policy:'entry_break_even_v1'},
        condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1'}},
       {id:'rule2',module:'exit',intent:{action:'close',position_step:'holding2',original_fraction:'0.5'},
        condition:{kind:'at_or_below',source:'mt4_exit_v1'}}]}}]});
   return json({next_cursor:null,items:[{template_id:'be',version:4,name:'保本示例',
     body:{slots:['holding1'],steps:[{module:'protection',intent:{action:'modify',position_step:'holding1',sl_policy:'entry_break_even_v1'},
       condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1.5'}}]}}]});
  }
  if(url.pathname==='/api/trading/plans') {
   const body=JSON.parse(raw);
   const transfer=!(Object.keys(body.spec.external??{}).length) && !!Object.keys(body.spec.takeover??{}).length;
   if(transfer){
    assert.ok(Object.keys(body.spec.takeover).length>=1);
    if(process.env.MOBILE_ADD_TEMPLATE_ONLY){
     assert.equal(body.expected_version,0);
     assert.deepEqual(body.spec.template_source,{template_id:'add',version:1,instances:[[
       body.spec.steps.find(s=>s.module==='add').id]]});
     const add=body.spec.steps.find(s=>s.module==='add');
     assert.equal(add.requires_break_even,true);
     assert.equal(add.intent.order_type,'buy');
     assert.equal(add.condition.source,'mt4_exit_v1');
     assert.equal(add.condition.kind,'at_or_above');
     assert.equal(add.intent.sl,'1.102');
     assert.equal(body.spec.group_budget_usd,'120');
     Object.assign(plan,{version:1,approved_version:null,state:'draft',spec:body.spec,digest:'f'.repeat(64)});
     return json(plan);
    }
    if(process.env.MOBILE_CROSS_TEMPLATE_ONLY){
     assert.equal(body.expected_version,0);
     assert.equal(body.spec.template_source.template_id,'cross');
     assert.equal(body.spec.template_source.instances.length,1);
     const instance=body.spec.template_source.instances[0];
     assert.equal(instance.length,2);
     const bound=instance.map(id=>body.spec.steps.find(s=>s.id===id));
     assert.deepEqual(bound.map(s=>s.module),['protection','exit']);
     assert.equal(bound[0].intent.sl_policy,'entry_break_even_v1');
     assert.equal(bound[1].intent.original_fraction,'0.5');
     assert.notEqual(bound[0].intent.position_step,bound[1].intent.position_step);
     Object.assign(plan,{version:1,approved_version:null,state:'draft',spec:body.spec,digest:'f'.repeat(64)});
     return json(plan);
    }
    assert.equal(body.plan_id,plan.id);
    assert.equal(body.expected_version,plan.version);
    Object.assign(plan,{version:plan.version+1,spec:body.spec,digest:'f'.repeat(64)});
    return json(plan);
   }
   assert.equal(body.expected_version,0);
   if(process.env.MOBILE_TEMPLATE_ONLY) {
    assert.deepEqual(body.spec.template_source,{template_id:'be',version:4,instances:body.spec.steps.map(s=>[s.id])});
    assert.equal(new Set(body.spec.steps.map(s=>s.id)).size,2);
    assert.ok(body.spec.steps.every(s=>s.condition.threshold==='1'&&!s.rule_id));
   }
   assert.equal(!!body.spec.group_external,!!process.env.MOBILE_GROUP_EXTERNAL);
   assert.deepEqual(Object.values(body.spec.external).map(o=>o.ticket),['12345678','12345679']);
   assert.deepEqual(body.spec.steps.map(s=>s.intent.position_step),Object.keys(body.spec.external));
   assert.equal(body.spec.max_account_risk_usd,'10');
   assert(body.spec.steps.every(s=>s.intent.max_spread==='0.00030' && s.intent.max_loss_usd==='10'));
   Object.assign(plan,{spec:body.spec,digest:'f'.repeat(64)});
   return json(plan);
  }
  if(url.pathname==='/api/trading/preview') {
   const external=Object.keys(plan.spec.external??{}).length>0;
   if(!external) {
    const positions=plan.spec.positions??{}, takeover=plan.spec.takeover??{};
    return json({group_external:false,issues:process.env.MOBILE_CONFLICT?['MANAGEMENT_CONFLICT']:[],
     version:plan.version,approved_version:plan.approved_version??null,digest:plan.digest,review_digest:'d'.repeat(64),immediate:[],
     holdings:Object.fromEntries(Object.entries(positions).map(([alias,pid])=>{
      const order=account.snapshot.orders.find(o=>o.position?.position_id===pid)??account.snapshot.orders[0];
      return [alias,{...order,prior:takeover[alias]?[{step_id:'half-a',module:'exit',state:'kept'}]:[],
       basis:'entry',initial_sl:order.position?.initial_sl??order.sl,entry:order.open_price,
       from_plan:order.position?.manager_plan_id??null}];
     })),
     steps:plan.spec.steps.map(s=>{
      const alias=s.intent.position_step??s.trigger??Object.keys(positions)[0];
      return {module:s.module,alias,step_id:s.id,side:'Bid',comparison:'≥',level:'1.11020',state:'waiting',change:'kept',
        lots:s.intent.lots,stop:s.intent.sl,requires_break_even:s.requires_break_even,
        ...(s.module==='add'?{worst_risk:'11',group_risk:'30',account_risk:'30',available:'90'}:{})};
     })});
   }
   return json({group_external:!!plan.spec.group_external,issues:process.env.MOBILE_CONFLICT?['MANAGEMENT_CONFLICT']:[],version:1,approved_version:null,digest:plan.digest,
    review_digest:'d'.repeat(64),immediate:[],
    holdings:Object.fromEntries(Object.entries(plan.spec.external).map(([alias,o],i)=>[alias,{...account.snapshot.orders[i],
      prior:[],basis:'adoption',initial_sl:'1.09000',entry:'1.10010',from_plan:null}])),
    steps:plan.spec.steps.map(s=>({module:s.module,alias:s.intent.position_step,step_id:s.id,side:'Bid',comparison:'≥',level:'1.11020',state:'waiting'}))});
  }
  if(url.pathname==='/api/trading/plans/plan-fixture/apply'){
   const body=JSON.parse(raw);
   assert.equal(body.review_digest,'d'.repeat(64));
   assert.equal(body.approved_version,0);
   Object.assign(plan,{approved_version:1,approved_spec:plan.spec,state:'active'});
   return json(plan);
  }
 }
 if (process.env.MOBILE_AMENDMENT_ONLY) {
  if(process.env.MOBILE_RENEWAL_ONLY) {
   if(url.pathname==='/api/trading/plans') {
    const body=JSON.parse(raw);
    assert.deepEqual(body.spec.positions,{p1:'kept'});
    assert(!body.spec.external && !body.spec.takeover);
    assert(body.spec.expires_at>Date.now()+3590000);
    assert.deepEqual(body.spec.steps,plan.approved_spec.steps);
    Object.assign(plan,{version:2,digest:'b'.repeat(64),spec:body.spec});
    plan.workflow.candidate_version=2;
    return json(plan);
   }
   if(url.pathname==='/api/trading/preview')return json({version:2,digest:plan.digest,approved_version:1,
    review_digest:'c'.repeat(64),issues:[],immediate:[],holdings:{p1:{ticket:'12345678',lots:'0.12',sl:'1.09',tp:'0'}},steps:[]});
   if(url.pathname.endsWith('/apply')){
    assert.equal(JSON.parse(raw).review_digest,'c'.repeat(64));
    Object.assign(plan,{approved_version:2,state:'active',approved_spec:plan.spec});
    Object.assign(plan.workflow,{phase:'managed',group:'watching',candidate_version:null});
    return json(plan);
   }
  }
  if(url.pathname==='/api/trading/templates') return json({next_cursor:null,items:[{template_id:'be',version:1,name:'保本示例',
    body:{slots:['holding1'],steps:[{module:'protection',intent:{action:'modify',position_step:'holding1'},
      condition:{kind:'at_or_above',source:'mt4_exit_v1'}}]}}]});
  if(url.pathname==='/api/trading/plans') {
   const body=JSON.parse(raw);
   assert.equal(body.expected_version,plan.version);
   assert.deepEqual(body.spec.steps.map(s=>s.module),['entry','exit','protection']);
   const [exit,protection]=[body.spec.steps.find(s=>s.module==='exit'),body.spec.steps.find(s=>s.module==='protection')];
   assert.equal(exit.intent.original_fraction,'0.5');
   assert.equal(protection.intent.position_step,'entry');
   assert.equal(protection.intent.sl,'1.10020');
   assert.equal(protection.condition.source,'mt4_exit_v1');
   assert.equal(protection.condition.threshold,plan.version===1?'1.10750':'1.10900');
   if(plan.version===1) {
    assert.deepEqual(body.spec.template_source,{template_id:'be',version:1,instances:[[protection.id]]});
    Object.assign(exit.intent,{max_spread:'0.00001',max_loss_usd:'11',small_share_policy:'close_remaining'});
   } else {
    assert.equal(exit.intent.max_spread,'0.00001');
    assert.equal(exit.intent.max_loss_usd,'11');
    assert.equal(exit.intent.small_share_policy,'close_remaining');
   }
   assert.deepEqual(body.spec.steps[0].intent,intent);
   Object.assign(plan,{version:plan.version+1,digest:'b'.repeat(64),spec:body.spec});
   return json(plan);
  }
  if(url.pathname==='/api/trading/preview') return json({issues:plan.version===2?['SHARE_UNEXECUTABLE']:[],version:plan.version,approved_version:1,digest:plan.digest,
    review_digest:'c'.repeat(64),immediate:[plan.spec.steps[1].id],ticket:'12345678',lots:'0.12',entry:'1.10010',
    steps:plan.spec.steps.map((s,i)=>({module:s.module,step_id:s.id,side:'Bid',comparison:'≥',level:['','1.1102','1.1203'][i],lots:'0.06',state:['filled','immediate','waiting'][i]}))});
  if(url.pathname==='/api/trading/plans/plan-fixture/apply') {
   const body=JSON.parse(raw);
   assert.equal(body.review_digest,'c'.repeat(64));
   assert.equal(body.approved_version,1);
   if(!amendmentRequest){
    amendmentRequest=raw;
    if(!process.env.MOBILE_AMENDMENT_CONFLICT) Object.assign(plan,{approved_version:plan.version,approved_spec:plan.spec});
    return json({detail:'timeout'},504);
   }
   assert.equal(raw,amendmentRequest);
   if(process.env.MOBILE_AMENDMENT_CONFLICT) return json({code:'REVIEW_CHANGED',detail:'持仓已变化，请重新审阅'},409);
   return json(plan);
 }
 }
 if (url.pathname === '/api/trading/preview-entry') return json({plan_id:saved.id, version: saved.version, digest: saved.digest, issues: [], steps: []});
 if (url.pathname === '/api/trading/approve-entry') {
  Object.assign(saved, {approved_version: 1, approved_spec: saved.spec, state:'approved',
   entry_preparation:{mode:'pending',started_at:null}});
  return json(saved);
 }
 if (url.pathname === '/api/trading/control' && saved?.entry_preparation && JSON.parse(raw).plan_id === 'manual-fixture' && JSON.parse(raw).control === 'activate') {
  Object.assign(saved, {state:'active',entry_preparation:{...saved.entry_preparation,started_at:Date.now()}});
  return json(saved);
 }
 if (url.pathname === '/api/trading/plans/manual-fixture/apply') {
  const q = JSON.parse(raw);
  saved.approved_version = 1; saved.approved_spec = saved.spec; saved.state = 'active';
  saved.commands = [{ id: 'command-fixture', step_id: 'entry', state: 'accepted', payload: q }];
  return json(saved);
 }
 if (process.env.MOBILE_PLAN_UI_ONLY && url.pathname.startsWith('/api/trading/plans/'))
  return json([...account.plans, ...archived.plans].find(item=>item.id===url.pathname.split('/').at(-1)));
 if (url.pathname.startsWith('/api/trading/plans/')) {
  if(statusDetailGate && /\/(plan-fixture|snapshot-fixture)$/.test(url.pathname)) await statusDetailGate;
  const item=account.plans.find(item=>item.id===url.pathname.split('/').at(-1));
  return url.searchParams.get('account_id')===account.id && item ? json({...item,account_id:account.id}) : json({detail:'Unknown plan on this account'},404);
 }
 if(url.pathname==='/api/trading/preview'&&process.env.MOBILE_ORDER_REVIEW)
  return json({issues:[],impact_digest:'a'.repeat(64),manual_impacts:[{step_id:'manual',ticket:'12345678',manager_title:'EURUSD 回撤',version:2,skipped:[{module:'exit'},{module:'add'}]}]});
 if (url.pathname === '/api/trading/preview') {
  const target = saved?.spec?.schema_version === 2 ? saved : plan;
  return json({ issues: [], version: target.version ?? 1, approved_version: target.approved_version ?? null,
    digest: target.digest, review_digest: 'd'.repeat(64), immediate: [target.spec.steps[0].id],
    ticket: '', lots: '', entry: '', initial_sl: '',
    steps: target.spec.steps.map(step => ({ step_id: step.id, state: 'pending', module: step.module })) });
 }
 if (url.pathname === '/api/trading/plans') {
  if (failSave) { failSave = false; return json({ detail: '模拟保存超时，请查询同一请求' }, 504); }
  const q = JSON.parse(raw); saved = { ...plan, id: 'manual-fixture', spec: q.spec, commands: [] }; account.plans.push(saved); return json(saved);
 }
 if (url.pathname === '/api/trading/approve') {
  const p = account.plans.find(p => p.id === JSON.parse(raw).plan_id); p.approved_version = 1; p.approved_spec = p.spec; p.state = 'approved'; return json(p);
 }
 if (url.pathname === '/api/trading/commands') {
  const q = JSON.parse(raw); submitKey ||= q.idempotency_key; assert.equal(q.idempotency_key, submitKey);
  if (failSubmit) { failSubmit = false; return json({ detail: '回执暂未收到，查询同一请求' }, 504); }
  const command = { id: 'command-fixture', state: 'accepted', step_id: 'manual', payload: saved.spec.steps[0].intent };
  saved.commands = [command]; return json(command);
 }
 if (process.env.MOBILE_PLAN_UI_ONLY && url.pathname === '/api/trading/control') {
  const q=JSON.parse(raw), item=account.plans.find(plan=>plan.id===q.plan_id);
  item.state={activate:'active',pause_entries:'paused_entries',stop_management:'stopped',archive:'archived'}[q.control];
  return json(item);
 }
 if (url.pathname === '/api/trading/control') return json(plan);
 if (url.pathname === '/api/trading/events') return json({ items: [{ id: 'event-fixture', kind: 'command_unknown', observed_at: Date.now(), command_id: 'command-fixture', payload: { reason: '模拟未知结果' } }], next_cursor: null });
 if (url.pathname === '/api/settings/notifications') return json({ system_quiet_enabled: true, quiet_start: '23:00', quiet_end: '07:00', timezone: 'Asia/Shanghai' });
 if (url.pathname === '/api/advanced-charts/preferences') return json([]);
 if (url.pathname === '/api/advanced-charts/catalog') return json({});
 if (url.pathname === '/api/market-data/composites/'+chartId) return json({id:chartId,active_revision_id:'test',source:'composite',frames:['M1','M15','H1','D1'],status:'ready'});
 if (url.pathname === '/api/market-data/composites/'+chartId+'/chart' || (process.env.MOBILE_WATCH_R6 && /^\/api\/market-data\/composites\/(test|composite-fixture)\/chart$/.test(url.pathname))) {
  const hour=3600000, end=Math.floor(Date.now()/hour)*hour;
  return json({bars:Array.from({length:36},(_,i)=>({start:end-(36-i)*4*hour,end:end-(35-i)*4*hour,source_confirmed:true,time_closed:true,open:'1.10020',high:'1.10150',low:'1.09910',close:'1.10080'}))});
 }
 if (process.env.MOBILE_EXIT_PICKER_ONLY && url.pathname === '/api/market-data/composites/composite-fixture/chart') {
  const end=Math.floor(Date.now()/60000)*60000-60_000, start=end-14_400_000;
  return json({bars:[{start,end,source_confirmed:true,complete:true,open:'1.10010',high:'1.10120',low:'1.09940',close:'1.10080'}]});
 }
 if (url.pathname === '/api/market-data/resolve') return json({symbol:'EURUSD',source:'composite',price_description:'收盘价',source_display:'测试行情',name:'EURUSD',precision:5,calendar:'utc0',asset_type:'CRYPTO',frames:['M1','M15','H1','D1'],created:true,stream:false});
 if (url.pathname === '/api/charts/history-capabilities') return json({protocol:1,version:'test',mode:'continuous',max_bars:20000,workspace_bars:100000,default_bars:1000,task_seconds:30});
 if(['/api/charts/data','/api/charts/history-loads','/api/charts/reserve'].includes(url.pathname)){
  const q=raw?JSON.parse(raw):{},c=q.query||q,step={M1:60000,M15:900000,H1:3600000,D1:86400000}[c.timeframe]||3600000;
  const end=Math.floor((c.before||Date.now())/step)*step;
  const bars=Array.from({length:500},(_,i)=>{
   const start=end-(500-i)*step, mid=1.1005+Math.sin(start/3600000)*0.0005;
   return {start,end:start+step,open:String(mid-0.00005),high:String(mid+0.00015),low:String(mid-0.00015),close:String(mid+0.00005),complete:true,revision:1};
  });
  const result={bars,has_more:true,next_before:bars[0].start,pending:[],revision_id:'b'.repeat(64),input_revision:1,as_of:Date.now()};
  return json(url.pathname==='/api/charts/history-loads'?{load:{id:'fixture-load',state:'ready',pages:1},result}:result);
 }
 if (url.pathname === '/api/notification-center/snapshot') return json({ events: [], cursor: 'fixture' });
 if (url.pathname === '/api/market-data/series/page') return json({ items: [], next_offset: null });
 if (url.pathname === '/api/charts/stream/events') { streams.add(res); res.writeHead(200, { 'Content-Type': 'text/event-stream' }); res.write('event: heartbeat\ndata: {}\n\n'); req.on('close', () => streams.delete(res)); return; }
 if (url.pathname.startsWith('/api/charts/stream/')) return json({ ok: true });
 if (url.pathname.startsWith('/api/')) return json({}, 404);
 let file = path.join(dist, decodeURIComponent(url.pathname));
 if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
 if (!fs.existsSync(file) && url.pathname.startsWith('/m')) file = path.join(dist, 'm/index.html');
 if (!file.startsWith(dist + path.sep) || !fs.existsSync(file)) { res.writeHead(404); return res.end(); }
 res.writeHead(200, { 'Content-Type': { '.js': 'application/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml' }[path.extname(file)] || 'application/octet-stream' });
 let body=fs.readFileSync(file);
 if(/^chart\.[a-f0-9]+\.js$/.test(path.basename(file)))body=Buffer.from(`const Original=TradingView.widget;TradingView.widget=function(...args){const widget=new Original(...args);globalThis.MW_TEST_WIDGET=widget;return widget;};\n`+body);
 res.end(body);
});
(async () => {
 await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
 const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE, args: ['--no-sandbox','--disable-dev-shm-usage'] });
 const context = await browser.newContext({ viewport: { width: 375, height: 812 }, isMobile: true, hasTouch: true, serviceWorkers: 'block',
   ...(process.env.MOBILE_PARITY?{locale:'zh-CN',timezoneId:'Asia/Shanghai',deviceScaleFactor:1,reducedMotion:'reduce'}:{}) }), page = await context.newPage();
 page.on('pageerror', e => {errors.push(e.message);console.error('PAGE ERROR',e.stack)});page.on('crash',()=>console.error('PAGE CRASH'));
 const dialog = () => page.locator(':is([role="dialog"], .trading-plan-page):visible').last();
 const planPage = page.locator('.trading-plan-page');
 const planScroll = planPage.locator('.trading-plan-scroll');
 const trade = page.getByRole('region', { name: '交易', exact: true });
 const nav = page.getByRole('navigation', { name: '主导航' });
 const settle = () => page.waitForTimeout(850);
 const filterHistory = async (kind) => {
  await trade.getByRole('button',{name:'筛选历史记录',exact:true}).click();
  await dialog().getByRole('button',{name:kind,exact:true}).click();
  await dialog().getByRole('button',{name:'应用',exact:true}).click();
  await expect(dialog()).toHaveCount(0);
 };
 const close = async () => {
  const handle = await dialog().elementHandle();
  if (await handle.evaluate(el => el.classList.contains('trading-plan-page'))) {
   const url = page.url();
   await dialog().getByRole('button', { name: '返回', exact: true }).click();
   await expect.poll(() => page.url()).not.toBe(url);
   return;
  }
  await dialog().getByRole('button', { name: '关闭', exact: true }).click();
  await expect.poll(() => handle.evaluate(el => el.isConnected)).toBe(false);
 };
 const open = async () => { await nav.getByRole('link', { name: '交易', exact: true }).click(); await expect(trade).toBeVisible(); };
 const touch = await context.newCDPSession(page);
 const pull = async (surface = trade.locator('.trading-panel-scroll')) => {
  await surface.evaluate(el => {el.scrollTop=0;});
  await page.evaluate(() => window.scrollTo(0,0));
  const box = await surface.boundingBox();
  const x = box.x + box.width - 32, y = Math.max(box.y, 0) + 24;
  await touch.send('Input.dispatchTouchEvent', {type:'touchStart',touchPoints:[{x,y}]});
  for (let i=1;i<=7;i++) await touch.send('Input.dispatchTouchEvent', {type:'touchMove',touchPoints:[{x,y:y+24*i}]});
  await touch.send('Input.dispatchTouchEvent', {type:'touchEnd',touchPoints:[]});
 };
 const refreshAccountRead = async () => {
  const response = page.waitForResponse(r => new URL(r.url()).pathname === accountsPath && r.ok());
  await pull();
  await response;
 };
 const shot = async name => {
  await settle();
  const editor = page.locator('.plan-entry-page');
  const surface = await dialog().count() ? dialog() : await editor.count() ? editor : trade;
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + ' page overflow');
  assert(await surface.evaluate(el => el.scrollWidth <= el.clientWidth + 1), name + ' content overflow');
  await page.screenshot({ path: path.join(out, name + '.png') });
 };
 async function screens(name){
  if(!process.env.MOBILE_PARITY){
   if(name!=="main"||!process.env.MOBILE_OVERVIEW_ONLY)return;
  }
  const original=page.viewportSize();
  const appearance=await page.evaluate(()=>[document.querySelector(".mobile-app").dataset.theme,document.documentElement.style.fontSize]);
  await settle();
  for(const width of [320,375,412])for(const theme of ['light','dark'])for(const font of [14,21]){
   await page.setViewportSize({width,height:width===320?640:width===412?915:812});
   await page.evaluate(async({theme,font})=>{
    document.querySelector('.mobile-app').dataset.theme=theme;
    document.documentElement.style.fontSize=font+'px';
    document.querySelectorAll('.mobile-drawer-scroll,.trading-plan-scroll').forEach(el=>el.scrollTop=0);
    if(!document.querySelector('[role="dialog"],.trading-plan-page'))document.querySelectorAll('.trading-panel-scroll,.mobile-tabs-carousel > .overflow-hidden').forEach(el=>el.scrollTop=0);
    await document.fonts.ready;
    await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
   },{theme,font});
   const key=process.env.MOBILE_PARITY?[width,theme,font,name].join('-'):'overview-'+[width,theme,font].join('-');
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),key+' page overflow');
   if(name!=='chart')assert(await page.evaluate(()=>{
    const sheet=[...document.querySelectorAll('[role="dialog"]')].findLast(el=>el.clientWidth>0);
    const surface=sheet ?? document.querySelector('.trading-plan-scroll, .plan-entry-page') ?? document.querySelector('.trading-page');
    return !!surface && surface.scrollWidth<=surface.clientWidth+1;
   }),key+' content overflow');
   if (name === 'archive-account-drawer-expanded') {
    const layout = await dialog().locator('[data-archive-child]').evaluateAll(rows => rows.map(row => {
     const broker = row.querySelector('.trading-account-broker');
     const details = row.querySelector('.trading-account-details');
     const login = row.querySelector('.trading-account-login').getBoundingClientRect();
     const badges = Array.from(details.querySelectorAll('[data-slot="badge"]'), badge => badge.getBoundingClientRect());
     const right = row.getBoundingClientRect().right;
     return {
      brokerOnFirstLine: broker.getBoundingClientRect().bottom <= login.top + 1.5,
      badgesFollowLogin: badges.every(badge => badge.left >= login.right && badge.top < login.bottom && badge.bottom > login.top),
      allVisible: broker.scrollWidth <= broker.clientWidth + 1 && badges.every(badge => badge.right <= right + 1),
     };
    }));
    assert(layout.every(row => Object.values(row).every(Boolean)), `${key} archived two-line layout: ${JSON.stringify(layout)}`);
   }
   await page.screenshot({path:path.join(out,key+'.png'),animations:'disabled',timeout:30000});
  }
  await page.setViewportSize(original);
  await page.evaluate(([theme,size])=>{
   document.querySelector('.mobile-app').dataset.theme=theme;
   document.documentElement.style.fontSize=size;
  },appearance);
 }
 try {
  if(process.env.MOBILE_WATCH_R6){
   const at=Date.now();
   account.generation=1;account.sequence=21;
   account.watch_v1=true;
   account.touch_entry_v1=true;
   account.entry_editor_v1=true;
   account.opening_editor_v2=true;
   account.snapshot.instruments[0].trade_allowed=true;
   account.trend_pending={current:true,format:13,gtc:{admitted:true,required:12,missing:[]},symbols:{EURUSD:{gtc:{can_submit:true,rolling:true,kinds:['buy_stop','sell_stop']}}}};
   account.exit_sources={EURUSD:{composite_id:'test',revision_id:'R',mapping_id:'M',calendar:'ny17'}};
   account.watch_health={worker:at,notifications:'phone_topic_missing',
     market:{calendar:'limited',states:{EURUSD:{phase:'closed',until:at+60000}}}};
   for(const symbol of ['AUDUSD','NZDUSD','GBPUSD']){
     account.snapshot.instruments.push({...account.snapshot.instruments[0],symbol});
     if(symbol!=='NZDUSD')account.exit_sources[symbol]={...account.exit_sources.EURUSD,revision_id:symbol};
     account.trend_pending.symbols[symbol]={gtc:{...account.trend_pending.symbols.EURUSD.gtc,rolling:symbol!=='GBPUSD'}};
   }
   const orders=['1.06250','1.06240','1.06230'].map((open_price,i)=>({
     ticket:String(i+1),symbol:'EURUSD',status:'position',order_type:'sell',open_price,
     lots:i===2?'0.04':'0.03',sl:i?'1.06500':'1.06250',tp:['1.06000','1.05900','1.05800'][i],
     profit:'1',commission:'-0.1',swap:'0'}));
   const wf={created_at:Date.UTC(2025,0,1,1,2),group:'watching',positions:3,pending:1,in_flight:[],next:[],as_of:at,phase:'managed',
     running:true,managing:true,remaining:'0.10',freshness:'fresh',watch_verified_at:at,watch_reliable:true,
     watch_orders:[...orders,{...orders[0],ticket:'4',status:'pending',order_type:'sell_stop',open_price:'1.06270'}]};
   const signed={...spec,schema_version:2,entry_policy:{mode:'touch_v1',parts:4},
     expires_at:null,management_end:'until_flat',steps:[{id:'entry',module:'entry',intent:{...intent,order_type:'sell_stop'}}]};
   const active={...plan,spec:signed,approved_spec:signed,approved_version:1,state:'active',workflow:wf,
     broker_review:{...review,orders:wf.watch_orders,quantity_difference:{}},watch_protection:true,
     managed_positions:orders.map(o=>({position_id:'p'+o.ticket,ticket:o.ticket,manager_plan_id:plan.id,manager_version:1}))};
   account.plans=[active,{...active,id:'missing',workflow:{...wf,group:'processing',phase:'reconcile',
     position_conflict:true,watch_orders:[{...orders[0],sl:'0'}]}}];
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   const card=trade.locator('[data-trading-group=watch] .oms-ticket-card');
   await expect(card).toContainText('2.70 USD');
   await expect(trade.locator('.watch-health,.watch-issue,.watch-prices')).toHaveCount(0);
   await expect(trade.locator('.watch-unit')).toContainText('UTC+8');
   await expect(trade.locator('.watch-dates time')).toHaveText('2025-01-01 09:02');
   for(const name of ['持仓','挂单','全部']){
     await trade.locator('.watch-filters').getByRole('button',{name,exact:true}).click();
     await expect(card).toHaveCount(1);
     await expect(trade.locator('[data-trading-group=attention]')).toContainText('缺止损');
   }
   for(const width of [320,375,390,412])for(const scheme of ['light','dark'])for(const percent of [100,150]){
     await page.setViewportSize({width,height:700});
     await page.emulateMedia({colorScheme:scheme});
     await page.evaluate(p=>document.documentElement.style.fontSize=p+'%',percent);
     assert.ok(await card.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
     await page.screenshot({path:path.join(out,'watch-'+width+'-'+scheme+'-'+percent+'.png')});
   }
   assert.deepEqual(errors,[]);
   await page.evaluate(()=>document.documentElement.style.fontSize='100%');
   await trade.getByRole('button',{name:'新建交易计划',exact:true}).click();
   await expect(dialog().getByText('从模板创建')).toHaveCount(0);
   await dialog().getByRole('button',{name:/^新建计划/}).click();
   const form=page.locator('.plan-entry-page');
   await expect(form.locator('.plan-editor-module')).toHaveCount(4);
   await expect(form.locator('[data-module=add]')).toContainText('暂不开放');
   await expect(form.locator('[data-module=add] button')).toHaveCount(0);
   await form.locator('[data-module=entry] .plan-editor-trigger').click();
   await expect(form.locator('.watch-frames button')).toHaveText(['H1','H4','D1']);
   await form.locator('.watch-frames').getByText('H4',{exact:true}).click();
   await expect(form.locator('.watch-frames [aria-pressed=true]')).toHaveText('H4');
   await expect(form.locator('#plan-lots')).toHaveValue('');
   await expect(form.locator('#plan-sl')).toHaveValue('');
   await expect(form.locator('#plan-loss')).toHaveValue('');
   await expect(form.locator('#plan-risk')).toHaveValue('');
   await form.locator('summary').filter({hasText:'执行限制'}).click();
   await expect(form.locator('#plan-deviation')).toBeVisible();
   await expect(form.locator('.entry-modes')).toHaveCount(0);
   await page.screenshot({path:path.join(out,'watch-create.png')});
   await form.locator('#plan-symbol').click();
   await expect(page.getByRole('option',{name:'AUDUSD',exact:true})).toBeVisible();
   for(const name of ['NZDUSD','GBPUSD'])await expect(page.getByRole('option',{name,exact:true})).toHaveCount(0);
   await page.getByRole('option',{name:'AUDUSD',exact:true}).click();
   assert.deepEqual(errors,[]);
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.locator('[data-trading-group=watch] .oms-ticket-card').click();
   await expect(dialog().locator('.plan-next-card')).toContainText('余挂 1 票 · 0.03 手');
   await expect(dialog().locator('.plan-next-card .metrics')).toContainText('3 笔 · 0.10 手');
   await page.screenshot({path:path.join(out,'watch-partial.png')});
   await dialog().getByRole('button',{name:'查看挂单',exact:true}).click();
   await expect(dialog().locator('.plan-broker-orders')).toBeVisible();
   await dialog().getByRole('button',{name:'计划管理',exact:true}).click();
   await dialog().getByRole('button',{name:'验证计划',exact:true}).click();
   await expect(page.locator('.oms-validation')).toContainText('模拟通过');
   await expect(page.locator('.oms-validation')).toContainText('当前执行条件');
   await expect(page.locator('.oms-validation')).toContainText('休市等待');
   await expect(page.locator('.oms-validation')).toContainText('模拟执行结果');
   await expect(page.locator('.oms-validation')).not.toContainText('异常演练');
   const validation=requests.find(r=>r.path==='/api/trading/validations'&&r.method==='POST');
   assert.equal(validation.body.origin,'current');
   assert.equal(validation.body.snapshot.sequence,21);
   await page.screenshot({path:path.join(out,'watch-validation.png')});
   await page.locator('.oms-validation').getByText('固定止损',{exact:false}).first().click();
   await expect(page.locator('.oms-validation')).toContainText('completed');
   await page.locator('.validation-plot canvas').first().waitFor({state:'attached'});
   await page.getByLabel('演练事件').press('End');
   await expect(page.locator('.oms-validation section')).toContainText('平 1.0980');
   await page.screenshot({path:path.join(out,'validation-chart.png')});
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.getByRole('button',{name:'更多计划操作'}).click();
   await dialog().getByRole('button',{name:'计划验证记录'}).click();
   await expect(page.locator('.oms-validation')).not.toContainText('账户联合演练');
   await page.locator('.oms-validation').getByText(/EURUSD/).first().click();
   await expect(page.locator('.oms-validation')).toContainText('已核对平仓');
   active.workflow={...wf,controls_enabled:true};
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.locator('[data-trading-group=watch] .oms-ticket-card').click();
   await dialog().getByRole('button',{name:'计划管理',exact:true}).click();
   await dialog().getByRole('button',{name:'调整计划',exact:true}).click();
   const edit=page.locator('.plan-amend');
   await expect(edit).toContainText('不含余挂 #4');
   await edit.getByLabel('保本触发价').fill('1.06100');
   await edit.getByLabel('固定止盈价').fill('1.05800');
   await expect(edit).not.toContainText('多少 R');
   await expect(edit).not.toContainText('管理几小时');
   await page.screenshot({path:path.join(out,'watch-adjust.png')});
   assert.deepEqual(errors,[]);
   for(const pending of [false,true]){
     account.observed_at=account.snapshot.captured_at=Date.now();
     const rows=pending?wf.watch_orders.slice(3):orders;
     active.workflow={...wf,phase:pending?'pending':'fixed_stop',positions:pending?0:3,
       pending:pending?1:0,watch_orders:rows,watch_verified_at:Date.now()};
     if(pending){
       signed.steps[0].condition={kind:'price_signal',source:'price_signal_v1',signal:{
         ...account.exit_sources.EURUSD,timeframe:'H4',basis:'trend',direction:'below',points:[1,2].map(i=>({start:at-(4-i)*14400000,field:'low',price:'1.06270'})),trend_pending_v1:{missed:'wait'}}};
       active.workflow.touch_update={latest_due_at:at-60000,evaluated_at:at-30000,last_confirmed_at:at,next_due_at:at+60000};
       active.commands=[1,2].map(version=>({id:'edit'+version,version,state:'succeeded',updated_at:at,
         payload:{action:'modify',symbol:'EURUSD',ticket:'4',price:version===1?'1.06270':'1.09999'}}));
       active.timeline=[{payload:{},kind:'command_dispatched',observed_at:at-1000,command_id:'edit1'}];
     }
     active.broker_review.orders=rows;
     active.managed_positions=pending?[]:active.managed_positions;
     account.plans=[active];
     await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
     await trade.getByRole('tab',{name:'计划',exact:true}).click();
     await trade.locator('[data-trading-group=watch] .oms-ticket-card').click();
     if(pending){
       await expect(dialog().getByRole('button',{name:'查看挂单',exact:true})).toBeVisible();
       await expect(dialog().locator('.plan-next-card .focusTitle')).toHaveText('卖出 0.03 手');
       await expect(dialog().locator('.plan-next-card .focus')).toContainText('Bid ≤ 1.06270');
       await expect(dialog().locator('.plan-next-card .entry-plot')).toBeVisible();
       await dialog().getByText('入场依据与券商核对',{exact:true}).click();
       await dialog().getByText('为什么没有成交',{exact:true}).click();
       await expect(dialog().getByText('最近应复核',{exact:true})).toBeVisible();
       await dialog().getByText(/本版挂单与改撤记录 · 1/).click();
       await expect(dialog().getByText(/改价 #4.*申请价 1.06270.*发送/)).toBeVisible();
       await expect(dialog()).not.toContainText('1.09999');
       delete signed.steps[0].condition;
       active.commands=plan.commands;
       active.timeline=plan.timeline;
       assert(await dialog().locator('.plan-next-card').evaluate(el=>el.querySelector('.focus').clientWidth>el.clientWidth*.9),'pending focus must span the card');
     }else{
       const hero=dialog().locator('.plan-next-card');
       await expect(hero.locator('.entry-plot')).toBeVisible();
       await expect(hero.locator('.metrics')).toContainText('分层查看');
       await expect(hero.locator('.metrics')).toContainText('+2.70');
       await expect(hero).not.toContainText('止损均价');
       await expect(hero).not.toContainText('等待挂单成交');
       await expect(hero.locator('[data-level=均价]')).toContainText('1.06239');
       await expect(dialog().getByRole('button',{name:'查看持仓 · 3'})).toBeVisible();
       await expect(dialog().locator('.oms-overview .rule')).toHaveCount(3);
     }
     await page.screenshot({path:path.join(out,pending?'watch-pending.png':'watch-held.png')});
   }
   assert.deepEqual(errors,[]);
   const previous={...active};
   active.version=2;
   active.workflow={...wf,active_version:1,candidate_version:2,phase:'fixed_stop',positions:3,
     pending:0,watch_orders:orders,watch_verified_at:Date.now()};
   active.broker_review={...previous.broker_review,orders};
   active.spec={...signed,steps:[...signed.steps,{id:'draftOnly',module:'exit',
     condition:{source:'mt4_r_v1',kind:'at_or_above',threshold:'3'},
     intent:{action:'close',original_fraction:'1/3'}}]};
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.locator('[data-trading-group=watch] .oms-ticket-card').click();
   await expect(dialog().locator('.plan-next-card .entry-plot')).toBeVisible();
   await expect(dialog().locator('.plan-next-card')).not.toContainText('3R');
   await expect(dialog().locator('.plan-revision-note')).toContainText('v2 待批准');
   await expect(dialog().locator('.plan-rule-changes')).toContainText('3R · 原仓 1/3');
   await expect(dialog().getByRole('button',{name:'审阅修改',exact:true})).toBeVisible();
   Object.assign(active,previous);
   // All three orders share an R basis. Changing a ticket in the rule list must not change the hero.
   const uniform=orders.map(o=>({...o,open_price:'1.10000',sl:'1.10000',tp:'0'}));
   const exits=uniform.map((o,i)=>({id:'exit'+i,module:'exit',intent:{...intent,action:'close',lots:['0.01','0.02','0.02'][i]},
     condition:{source:'mt4_r_v1',kind:'at_or_above',threshold:'2'}}));
   const saved={...active};
   // Reserve a new identity for the first cold read, then reopen the same plan after a reload.
   active.id='snapshot-fixture';
   const nextScenario=async (kind)=>{
     const now=Date.now();
     account.observed_at=account.snapshot.captured_at=account.watch_health.worker=now;
     const pending=kind==='pending';
     account.snapshot.quotes.EURUSD={bid:'1.09690',ask:'1.09700',observed_at:now};
     const items=pending?uniform.map(o=>({...o,status:'pending',order_type:'sell_stop',open_price:'1.09600'})):uniform;
     active.approved_spec=active.spec={...signed,steps:[...signed.steps,...exits]};
     active.broker_review={...saved.broker_review,orders:items,next_steps:exits.map(x=>x.id)};
     active.workflow={...wf,phase:pending?'pending':'managed',pending:pending?3:0,positions:pending?0:3,
       watch_verified_at:kind==='stale'?now-30000:now,watch_orders:items,in_flight:kind==='receipt'?['sent']:[]};
     active.rules=pending?[]:exits.map((x,i)=>({step_id:x.id,module:'exit',ticket:uniform[i].ticket,
       position_id:'p'+i,entry:'1.10000',initial_sl:'1.10200',side:'Ask',comparison:'≤',price_places:5,
       level:kind==='split'&&i===2?'1.09500':'1.09600',state:'waiting',label:'减仓',close_lots:x.intent.lots,
       progress_r:'1.50',observed_at:now,quote:'1.09700'}));
     await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
     await trade.getByRole('tab',{name:'计划',exact:true}).click();
     let release;
     if(kind==='uniform'||kind==='split') statusDetailGate=new Promise(resolve=>{release=resolve;});
     await trade.locator('[data-trading-group=watch] .oms-ticket-card').click();
     if(release){
       if(kind==='uniform'){
         await expect(dialog().locator('.plan-loading')).toBeVisible();
         await expect(dialog().locator('.watch-card,.hero:not(.plan-loading)')).toHaveCount(0);
       }else{
         await expect(dialog().locator('.plan-next-card .entry-plot')).toBeVisible();
         await expect(dialog().locator('.plan-loading,.watch-card,.plan-next-card .track')).toHaveCount(0);
         await expect(dialog().locator('.plan-next-card .next-chart')).toBeDisabled();
       }
       release();
       statusDetailGate=undefined;
     }
     const hero=dialog().locator('.plan-next-card');
     await expect(hero.locator('.entry-plot')).toBeVisible();
     return hero;
   };
   const hero=await nextScenario('uniform');
   await expect(hero.locator('.focusTitle')).toHaveText('平仓 0.05 手');
   await expect(hero.locator('.track')).toHaveAttribute('aria-label','当前 1.50R，目标 2R');
   await expect(hero.locator('.metrics')).toContainText('3 笔 · 0.10 手');
   for(const width of [320,375,390,412])for(const theme of ['light','dark'])for(const size of [14,21]){
     await page.setViewportSize({width,height:844});
     await page.evaluate(([theme,size])=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=size+'px'},[theme,size]);
     assert(await hero.evaluate(el=>[el,...el.querySelectorAll('button,.metrics span')].every(x=>x.scrollWidth<=x.clientWidth+1)),'plan next overflow '+[width,theme,size]);
     if(width===375&&size===14)await hero.screenshot({path:path.join(out,'plan-next-'+theme+'.png')});
   }
   await hero.locator('.next-chart').click();
   await expect(page.locator('.trade-view').last()).toBeVisible();
   await nextScenario('split');
   await expect(hero.locator('.focusTitle')).toContainText('2 项规则');
   await expect(hero.locator('.track')).toHaveCount(0);
   await expect(hero.locator('.focus')).toContainText('1.09500');
   await nextScenario('receipt');
   await expect(hero.locator('.focusTitle')).toHaveText('核对交易结果');
   await expect(hero.locator('.track')).toHaveCount(0);
   await nextScenario('stale');
   await expect(hero.locator('.kicker')).toHaveText('上次核实');
   await expect(hero.locator('.track')).toHaveCount(0);
   await nextScenario('pending');
   await expect(hero.locator('.focusTitle')).toHaveText('卖出 0.10 手');
   await expect(hero.locator('.metrics')).toContainText('3 票 · 0.10 手');
   Object.assign(active,saved,{rules:undefined});
   assert.deepEqual(errors,[]);
   const latestDiagnostic = () => page.evaluate(async () => {
     const db = await new Promise(resolve => {
       const req = indexedDB.open('mw-mobile');
       req.onsuccess = () => resolve(req.result);
     });
     try {
       const records = await new Promise(resolve => {
         const req = db.transaction('records').objectStore('records').getAll();
         req.onsuccess = () => resolve(req.result);
       });
       return records.flatMap(row => row.value).find(row => row?.action === '计划页状态')?.message;
     } finally { db.close(); }
   });
   for(const [phase,expected] of [['halted','券商限制待核对'],['waiting','等待报价'],['expected','行情异常'],['closed','市场休市']]){
     account.watch_health.market.states.EURUSD={phase};
     account.watch_health.worker=Date.now();
     if(phase!=='halted')delete account.snapshot.quotes.EURUSD;
     await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
     await trade.getByRole('tab',{name:'计划',exact:true}).click();
     await expect(trade.locator('.trading-plan-row').first()).toBeVisible();
     await expect(trade.locator('.watch-issue,.trading-notice')).toHaveCount(0);
     if(phase==='halted'||phase==='expected')await expect.poll(latestDiagnostic).toContain(expected);
   }
   assert.deepEqual(errors,[]);
   // A slow read must not replace management labels or duplicate a shared warning.
   account.observed_at=account.snapshot.captured_at=Date.now();
   active.workflow={...wf,phase:'fixed_stop',pending:0,watch_orders:orders,watch_verified_at:Date.now()};
   account.watch_health.market.states.EURUSD={phase:'open'};
   account.snapshot.quotes.EURUSD={bid:'1.06100',ask:'1.06110',observed_at:Date.now()};
   account.watch_health.worker=Date.now();
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   const watchRow=trade.locator('[data-trading-group=watch] .trading-plan-row');
   await expect(watchRow.locator('.plan-status')).toHaveText('固定止损');
   const height=await watchRow.evaluate(e=>e.offsetHeight);
   let release;
   const delayed=new Promise(resolve=>{release=resolve});
   const readPath=projected?'**/api/trading/state*':'**/api/trading/accounts';
   await page.route(readPath,async route=>{await delayed;await route.continue()});
   try {
     await page.waitForTimeout(16000);
     await expect(watchRow.locator('.plan-status')).toHaveText('固定止损');
     await expect(trade.getByText(/快照更新延迟/)).toHaveCount(0);
     await expect.poll(latestDiagnostic,{timeout:12000}).toContain('快照更新延迟');
     await expect(trade.locator('.trading-notice')).toHaveCount(0);
     await expect(watchRow.locator('.plan-status')).toHaveText('固定止损');
     assert.equal(await watchRow.evaluate(e=>e.offsetHeight),height);
     await expect(watchRow.locator('.watch-time,.plan-detail')).toHaveCount(0);
     account.observed_at=account.snapshot.captured_at=active.workflow.watch_verified_at=Date.now();
     account.snapshot.broker_online=false;
   } finally { release(); }
   await expect.poll(latestDiagnostic,{timeout:15000}).toContain('桥接离线');
   await expect(trade.locator('.trading-notice')).toHaveCount(0);
   account.snapshot.broker_online=true;
   account.watch_health.worker=Date.now();
   active.workflow.watch_verified_at=Date.now();
   account.snapshot.quotes.EURUSD.observed_at=Date.now();
   account.watch_health.worker=Date.now();
   await expect.poll(latestDiagnostic,{timeout:15000}).toBe('计划页异常已解除');
   await context.setOffline(true);
   await page.evaluate(()=>dispatchEvent(new Event('offline')));
   await expect.poll(latestDiagnostic).toBe('手机离线');
   await expect(trade.locator('.trading-notice')).toHaveCount(0);
   await context.setOffline(false);
   await page.evaluate(()=>dispatchEvent(new Event('online')));
   await expect(watchRow.locator('.plan-status')).toHaveText('固定止损');
   assert.equal(await watchRow.evaluate(e=>e.offsetHeight),height);
   assert.deepEqual(errors,[]);
   account.plans=[{...active,state:'completed',workflow:{...wf,group:'ended',phase:'completed',
     outcome_code:'closed',ended_at:Date.UTC(2026,1,3,2,0),positions:0,pending:0,watch_orders:[],running:false,managing:false}}];
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await expect(trade.locator('.watch-unit')).toContainText('UTC+8');
   await expect(trade.locator('.watch-result')).toContainText('平仓 0.15 手 · 3 笔');
   await expect(trade.locator('.watch-dates time')).toHaveText(['2025-01-01 09:02','2026-02-03 10:00']);
   await page.setViewportSize({width:320,height:700});
   await page.evaluate(()=>document.documentElement.style.fontSize='150%');
   assert.ok(await trade.locator('.watch-dates').evaluate(e=>e.scrollWidth<=e.clientWidth+1));
   assert.deepEqual(errors,[]);
   console.log('R6 watch route passed');
   return;
  }
  if(process.env.MOBILE_PLAN_GROUPS){
   account.watch_v1=true;
   dual=true;
   const at=Date.now();
   const wf={group:'processing',positions:0,pending:0,in_flight:[],next:[],as_of:at,freshness:'fresh'};
   const row=(id,state,phase,extra={})=>({...plan,id,state,approved_version:1,approved_spec:spec,
     broker_review:{...review,quantity_difference:{},orders:[]},workflow:{...wf,phase,...extra}});
   account.plans=[
     row('missed','expired','expired',{outcome_code:'unfilled'}),
     row('unverified','completed','completed'),
     row('interrupted','active','gap_review',{controls_enabled:true,watch_gap:{id:'gap',since:at-90000,recovered_at:at,reason:'BRIDGE_OFFLINE'}}),
     row('observing','active','observing',{group:'watching'}),
     row('blip','active','unstable',{group:'watching'}),
     row('retry','active','recovering',{group:'watching',watch_gap:{id:'retry',since:at-90000,recovered_at:at,reason:'BRIDGE_OFFLINE'}}),
     row('managed-pause','paused_entries','paused_managed',{group:'watching',managing:true,positions:1}),
     row('closed','completed','completed',{group:'ended',outcome_code:'closed',ended_at:at}),
     row('handed','transferred','transferred',{group:'ended',outcome_code:'transferred',ended_at:at})];
   account.page={counts:{processing:3,watching:4,ended:2},plans_total:9,snapshot:'groups',group_cursors:{}};
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   const opened=performance.now();
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await expect(trade.locator('.trading-plan-row .plan-status')).toHaveText(['到期未成交','结局待核对','中断待核对','等待入场','连接波动','正在恢复','管理持仓','已平仓','已转交']);
   await expect(trade.getByRole('heading',{name:/需要处理/})).toContainText('3');
   await expect(trade.getByRole('heading',{name:/已结束/})).toContainText('2');
   await expect(trade.getByRole('heading',{name:/正在值守/})).toContainText('4');
   const sample=trade.locator('.trading-plan-row').filter({hasText:/中断待核对|等待入场|连接波动|正在恢复|管理持仓/});
   await expect(sample).toHaveCount(5);
   await expect(sample.locator('.plan-status')).toHaveText(['中断待核对','等待入场','连接波动','正在恢复','管理持仓']);
   console.log('九计划分组与五条样本状态就绪（自动化 ms）',Math.round(performance.now()-opened));
   await expect(trade.locator('.plan-status').filter({hasText:'正在恢复'})).toHaveAttribute('data-tone','blocked');
   await trade.locator('.trading-plan-row').filter({hasText:'中断待核对'}).click();
   await expect(planPage.getByRole('button',{name:'查看交易日志'})).toBeVisible();
   await expect(planPage.locator('.next-review').getByText('已核对中断记录')).toBeVisible();
   await expect(planPage.locator('[aria-label="中断记录"]')).toHaveCount(0);
   await page.evaluate(()=>window.dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
   await trade.locator('.trading-plan-row').filter({hasText:'正在恢复'}).click();
   await expect(planPage).toContainText('正在恢复');
   await expect(planPage.locator('[aria-label="中断记录"]')).toHaveCount(0);
   await expect(planPage.getByText('已核对中断记录')).toHaveCount(0);
   return;
  }
  if(process.env.MOBILE_PLAN_STATUS){
   dual=true;
   const workflow={group:'watching',phase:'managed',managing:true,running:true,active_version:1,reason_code:'QUOTE_STALE',
     positions:1,remaining:'0.08',protected:1,pending:0,freshness:'fresh',in_flight:[],as_of:Date.now(),
     next:[{count:1,action:'modify',sl_policy:'entry_break_even_v1',condition:{source:'mt4_r_v1',kind:'at_or_above',threshold:'1'}}]};
   const current={...spec,title:'EURUSD 持仓保护',steps:[{...spec.steps[1],module:'protection',intent:{...intent,action:'modify',order_type:'sell'}}]};
   Object.assign(plan,{state:'active',approved_version:1,approved_spec:current,spec:current,workflow,broker_review:{...review,quantity_difference:{},orders:[{...account.snapshot.orders[0],order_type:'sell',lots:'0.08',sl:'1.10300'}]}});
   const entry={...spec,title:'EURUSD 突破卖出',steps:[{id:'entry',module:'entry',intent:{...intent,order_type:'sell_stop',price:'1.06771'}}]};
   account.page={counts:{processing:0,watching:2,ended:0},plans_total:2,snapshot:"status-page",group_cursors:{}};
   account.plans=[{...plan,id:'waiting-status',spec:entry,approved_spec:entry,workflow:{...workflow,phase:'observing',positions:0,remaining:null,managing:false,next:[]}},plan];
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   const rows=trade.locator('.trading-plan-row');
   await expect(rows.locator('.plan-status')).toHaveText(['等待入场','管理持仓']);
   await expect(rows.first()).toContainText('1.06771');
   await expect(rows.last()).toContainText('0.08 手');
   async function capture(name,root) {
    await settle();
    for(const theme of ['light','dark'])for(const width of [375,412])for(const font of [14,21]){
     await page.setViewportSize({width,height:812});
     await page.evaluate(({theme,font})=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=font+'px';},{theme,font});
     await page.waitForTimeout(130);
     const overflow=await root.evaluate(el=>el.scrollWidth-el.clientWidth);
     assert(overflow<=1,name+' overflow '+overflow);
     await page.screenshot({path:path.join(out,[name,theme,width,font].join('-')+'.png')});
    }
   }
   const back=async()=>page.evaluate(()=>window.dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
   await capture('list',trade.locator('.plan-list'));
   await trade.getByRole('button',{name:'计划状态说明'}).click();
   const glossary=page.locator('.oms-glossary');
   await expect(glossary.getByText('等待入场',{exact:true})).toBeVisible();
   await expect(glossary.getByText('当前账户 1 项')).toHaveCount(2);
   await capture('glossary',glossary);
   assert.equal(await glossary.evaluate(el=>el.closest('.mobile-full-page').getBoundingClientRect().top),0);
   await back();
   await expect(glossary).toHaveCount(0);
   let releaseDetail;
   statusDetailGate=new Promise(resolve=>{releaseDetail=resolve;});
   await rows.last().click();
   const trigger=planPage.getByRole('button',{name:'状态说明：管理持仓'});
   await expect(trigger).toBeVisible();
   await trigger.click();
   await expect(page.locator('.oms-explanation')).toBeVisible();
   plan.rules=[{step_id:'guard',module:'protection',ticket:'12345678',label:'保本',entry:'1.10000',initial_sl:'1.10300',level:'1.09700',side:'Ask',price_places:5,comparison:'≤',state:'waiting'}];
   plan.broker_review.complete=true;
   plan.broker_review.orders[0].status='position';
   releaseDetail();
   await expect(planPage.locator('div.oms-overview > section.hero')).toBeAttached();
   await settle();
   await expect(page.locator('.oms-explanation')).toBeVisible();
   await back();
   await expect(page.locator('.oms-explanation')).toHaveCount(0);
   await capture('detail',planScroll);
   await trigger.click();
   await expect(page.locator('.oms-explanation')).toContainText('已确认 1/1 笔');
   await capture('context',page.locator('.oms-explanation'));
   await page.getByRole('button',{name:'查看全部状态说明'}).click();
   await expect(glossary.locator('[aria-current]')).toContainText('管理持仓');
   await back();
   await expect(glossary).toHaveCount(0);
   await expect(trigger).toBeVisible();
   await trigger.click();
   await settle();
   await back();
   await expect(page.locator('.oms-explanation')).toHaveCount(0);
   await expect(trigger).toBeVisible();
   await close();
   await expect(rows).toHaveCount(2);
   assert.deepEqual(errors,[]);
   await context.setOffline(true);
   await page.evaluate(()=>dispatchEvent(new Event('offline')));
   await trade.getByRole('button',{name:'计划状态说明'}).click();
   await expect(glossary).toBeVisible();
   await glossary.getByText('需要处理',{exact:true}).click();
   await expect(glossary.getByText('待重新审阅',{exact:true})).toBeVisible();
   await back();
   await expect(glossary).toHaveCount(0);
   assert(!requests.some(r=>r.method==='POST'&&r.path.startsWith('/api/trading/')));
   await context.setOffline(false);
   await page.evaluate(()=>dispatchEvent(new Event('online')));
   const choose=trade.getByRole('button',{name:/选择交易账户，当前为/});
   await choose.click();
   await dialog().getByRole('radio',{name:/实盘/}).click();
   await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
   await trade.getByRole("tab",{name:"计划",exact:true}).click();
   await expect(rows).toHaveCount(0);
   await trade.getByRole('button',{name:'计划状态说明'}).click();
   await expect(glossary).toBeVisible();
   await expect(glossary.getByText(/当前账户/)).toHaveCount(0);
   await back();
   await expect(glossary).toHaveCount(0);
   await choose.click();
   await dialog().getByRole('radio',{name:/模拟/}).click();
   await trade.getByRole("tab",{name:"计划",exact:true}).click();
   await expect(rows).toHaveCount(2);
   await expect(rows.locator('.plan-status')).toHaveText(['等待入场','管理持仓']);
   assert.deepEqual(errors,[]);
   assert(!requests.some(r=>r.method==='POST'&&r.path.startsWith('/api/trading/')));
   console.log('Plan status, offline recovery, empty account, switching, glossary and back navigation passed');
   return;
  }
  if(process.env.MOBILE_ACCOUNT_PICKER_ONLY){
   dual=true;account.enabled=true;
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   const choose=trade.getByRole('button',{name:/选择交易账户，当前为/});
   await choose.click();
   const rows=dialog().locator('.trading-account-choice');
   const selectedMode=async mode=>{
    const values=await rows.evaluateAll(items=>items.map(row=>({
     mode:row.querySelector('[data-kind="mode"]').textContent,
     checked:row.querySelector('[role="radio"]').getAttribute('aria-checked')==='true',
     background:getComputedStyle(row).backgroundColor,
    })));
    assert.equal(values.filter(item=>item.checked).length,1,'only one radio is selected');
    const selected=values.find(item=>item.checked);
    assert.match(selected.mode,new RegExp(mode));
    assert.notEqual(selected.background,'rgba(0, 0, 0, 0)','selected account has a highlight');
    assert(values.filter(item=>!item.checked).every(item=>item.background==='rgba(0, 0, 0, 0)'),
     'enabled execution permission does not highlight the demo account');
   };
   await expect(dialog().getByRole('radio',{name:/模拟/})).toBeChecked();
   await expect(dialog().getByRole('switch',{name:/模拟.*交易许可/})).toBeChecked();
   await selectedMode('模拟');
   await expect(dialog().getByText(/^(已连接|已断开|连接异常|状态已过期)$/)).toHaveCount(0);
   await shot('picker-demo-selected');
   await dialog().getByRole('radio',{name:/实盘/}).click();
   await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
   await choose.click();
   await expect(dialog().getByRole('radio',{name:/实盘/})).toBeChecked();
   await selectedMode('实盘');
   await shot('picker-live-selected');
   await dialog().getByRole('radio',{name:/模拟/}).click();
   await expect(choose.locator('.trading-account-login')).toHaveText(account.display_login);
   assert.deepEqual(errors,[]);
   console.log('Account picker selected highlight follows only the selected account; connection status remains icon-only.');
   return;
  }
  if(process.env.MOBILE_CONNECTION_ONLY){
   dual=true;account.enabled=true;
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   const runtimeCard=trade.locator('.trading-runtime-summary');
   await expect(runtimeCard).toHaveCSS('border-radius','16px');
   const runtimeStyle=await runtimeCard.locator('button').evaluateAll(buttons=>buttons.map((button,index)=>({
    background:getComputedStyle(button).backgroundColor,top:getComputedStyle(button).borderTopWidth,
    inline:getComputedStyle(button).borderInlineStartWidth,index
   })));
   assert(runtimeStyle.every(({background,top,inline,index})=>background==='rgba(0, 0, 0, 0)'&&top==='0px'&&(index===0||inline==='1px')),
    'runtime counts share one card with interior separators');
   connectionCaptureOverride.set(account.id,Date.now()-31_000);
   await refreshAccountRead();
   await expect(trade.locator('.trading-assets')).toHaveAttribute('data-stale','true');
   const lamp = trade.locator('.trading-account-trigger .trading-connection-lamp');
   const checkAnimation = (state, reduced = false, target = lamp) => {
    const active = !reduced && ['connected','connecting'].includes(state);
    return expect.poll(() => target.evaluate(el => {
     const glow = getComputedStyle(el, '::after');
     const frames = el.getAnimations({subtree:true}).find(item => item.animationName === glow.animationName)?.effect.getKeyframes();
     return {state:el.dataset.state, animation:glow.animationName, duration:glow.animationDuration,
      width:getComputedStyle(el).width, frames:frames?.map(frame=>[Number(frame.opacity),frame.transform])};
    })).toEqual({state, animation:active ? 'trading-connection-breath' : 'none',
     duration:active ? (state==='connected' ? '2.8s' : '4s') : '0s', width:'10px',
     frames:active ? [[.15,'scale(0.6)'],[.55,'scale(1)'],[.15,'scale(0.6)']] : undefined});
   };
   const shotGlow = async () => {
    const state = await lamp.getAttribute('data-state');
    for (const [name,time] of [['low',0],['high',1400]]) {
     await lamp.evaluate((el, ms) => {
      const breathing = el.getAnimations({subtree:true}).find(animation=>animation.animationName === 'trading-connection-breath');
      breathing.pause();
      breathing.currentTime = ms;
     }, time);
     await expect(lamp).toBeVisible();
     await shot(`header-${state}-${name}`);
    }
    await lamp.evaluate(el => el.getAnimations({subtree:true})
     .find(animation=>animation.animationName === 'trading-connection-breath').play());
   };
   await checkAnimation('disconnected');
   await page.emulateMedia({reducedMotion:'reduce'});
   await checkAnimation('disconnected',true);
   await shot('header-disconnected-reduced');
   await page.emulateMedia({reducedMotion:'no-preference'});
   await shot('header-disconnected');
   assert(await trade.locator('.trading-assets .equity-primary strong').evaluate(el=>{
    const sample=document.createElement('span');sample.style.color='var(--muted)';el.closest('.mobile-app').append(sample);
    const muted=getComputedStyle(sample).color;sample.remove();return getComputedStyle(el).color===muted;
   }),'stale account balances use the muted color');
   connectionCaptureOverride.delete(account.id);
   await refreshAccountRead();
   await refreshAccountRead();
   await expect(trade.locator('.trading-assets')).not.toHaveAttribute('data-stale','true');
   const statusButton=trade.getByRole('button',{name:/选择交易账户，当前为/});
   await statusButton.click();
   const cachedConnectivity=dialog().getByRole('radio',{name:/模拟/}).locator('.trading-connection-lamp');
   await expect(cachedConnectivity).toHaveAttribute('aria-label','MT4 已连接');
   await checkAnimation('connected');
   await page.emulateMedia({reducedMotion:'reduce'});
   await checkAnimation('connected',true);
   await page.emulateMedia({reducedMotion:'no-preference'});
   const lastKnownConnection=await cachedConnectivity.getAttribute('aria-label');
   await close();
   await page.route('**'+accountsPath,route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'temporary read failure'})}));
   const failedRead=page.waitForResponse(r=>new URL(r.url()).pathname===accountsPath&&r.status()===503);
   await pull();await failedRead;
   await statusButton.click();
   await expect(cachedConnectivity).toHaveAttribute('aria-label',lastKnownConnection);
   await close();
   await page.waitForTimeout(16_000);
   await expect(trade.locator('.trading-assets')).toHaveAttribute('data-stale','true');
   await statusButton.click();
   await expect(cachedConnectivity).toHaveAttribute('aria-label','MT4 状态已过期');
   await expect(cachedConnectivity).toHaveAttribute('data-state','waiting');
   await checkAnimation('waiting');
   await page.emulateMedia({reducedMotion:'reduce'});
   await checkAnimation('waiting',true);
   await page.emulateMedia({reducedMotion:'no-preference'});
   await close();
   await shot('header-waiting');
   await expect(trade.getByRole('alert')).toHaveCount(0);
   await page.unroute('**'+accountsPath);
   await refreshAccountRead();
   await refreshAccountRead();
   await expect(trade.locator('.trading-assets')).not.toHaveAttribute('data-stale','true');
   const choose=trade.getByRole('button',{name:/选择交易账户，当前为/});
   await expect(choose).toBeVisible();
   await shotGlow();
   await shot('header-connected');
   await choose.click();
   const expectSelectedRow = async mode => {
    const rows = dialog().locator('.trading-account-choice');
    await expect(dialog().getByRole('radio',{name:new RegExp(mode)})).toBeChecked();
    const selection = await rows.evaluateAll(items => items.map(row => ({
     checked: row.querySelector('[role=radio]').getAttribute('aria-checked') === 'true',
     background: getComputedStyle(row).backgroundColor,
    })));
    assert.equal(selection.filter(row=>row.checked).length,1,'exactly one account row is selected');
    assert.notEqual(selection.find(row=>row.checked).background,'rgba(0, 0, 0, 0)','the selected account row is highlighted');
    assert(selection.filter(row=>!row.checked).every(row=>row.background==='rgba(0, 0, 0, 0)'),
     'trade-permission switches do not highlight unselected account rows');
   };
   await expectSelectedRow('模拟');
   const connectivity = mode => dialog().getByRole('radio',{name:new RegExp(mode)}).locator('.trading-connection-lamp');
   await expect(connectivity('模拟')).toHaveAttribute('aria-label','MT4 已连接');
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
   for (const [theme,muted,liveColors,demoColors] of [
    ['light','rgb(83, 96, 117)',['rgb(117, 83, 27)','rgb(247, 236, 212)'],['rgb(76, 96, 117)','rgb(232, 238, 244)']],
    ['dark','rgb(161, 173, 191)',['rgb(232, 203, 141)','rgb(58, 48, 32)'],['rgb(195, 209, 225)','rgb(41, 53, 68)']],
   ]) {
    await page.locator('.mobile-app').evaluate((el,value)=>el.dataset.theme=value,theme);
    for (const [mode,colors] of [['实盘',liveColors],['模拟',demoColors]]) {
     const row = dialog().getByRole('radio',{name:new RegExp(mode)});
     const login = row.locator('.trading-account-login');
     const badge = row.locator('[data-kind="mode"]');
     const currency = row.locator('[data-kind="currency"]');
     await expect(login).toHaveCSS('font-weight','400');
     await expect(login).toHaveCSS('color',muted);
     await expect(currency).toHaveCSS('color',muted);
     await expect(badge).toHaveCSS('color',colors[0]);
     await expect(badge).toHaveCSS('background-color',colors[1]);
    }
    await shot(`picker-palette-${theme}`);
   }
   await page.locator('.mobile-app').evaluate(el=>el.dataset.theme='light');
   for(const width of [320,375,412]){
    await page.setViewportSize({width,height:812});
    const geometry=await dialog().getByRole('radio').evaluateAll(rows=>rows.map(row=>{
     const broker=row.querySelector('.trading-account-broker').getBoundingClientRect();
     const login=row.querySelector('.trading-account-login').getBoundingClientRect();
     const tags=row.querySelector('.trading-account-details .trading-account-tags').getBoundingClientRect();
     const permission=row.parentElement.querySelector('[role=switch]').getBoundingClientRect();
     const right=row.parentElement.getBoundingClientRect().right;
     return {twoLines:broker.bottom<=login.top+1 && tags.top<login.bottom && tags.bottom>login.top,
      visible:tags.right<=right+1 && permission.right<=right+1};
    }));
    assert(geometry.every(row=>row.twoLines&&row.visible),`account rows fit at ${width}px: ${JSON.stringify(geometry)}`);
    await shot(`connection-${width}`);
   }
   live.snapshot.broker_online=false;
   await refreshAccountRead();
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
   await refreshAccountRead();
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 连接异常');
   await dialog().getByRole('radio',{name:/实盘/}).click();
   await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
   await checkAnimation('issue');
   await expect(choose.locator('.trading-channel')).toHaveAttribute('data-enabled','false');
   await choose.click();
   await expect(dialog().getByRole('switch',{name:/模拟.*交易许可/})).toBeChecked();
   await expectSelectedRow('实盘');
   await expect(dialog().getByText(/^(已连接|已断开|连接异常|状态已过期)$/)).toHaveCount(0);
   await expect(dialog().getByRole('radio',{name:/实盘/}).locator('.trading-connection-lamp')).toHaveAttribute('data-state','issue');
   for (const theme of ['light','dark']) {
    await page.locator('.mobile-app').evaluate((el,value)=>el.dataset.theme=value,theme);
    await shot(`picker-live-issue-${theme}`);
   }
   await page.locator('.mobile-app').evaluate(el=>el.dataset.theme='light');
   live.snapshot.broker_online=true;
   await refreshAccountRead();
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 连接中');
   await checkAnimation('connecting',false,connectivity('实盘'));
   await refreshAccountRead();
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
   connectionCaptureOverride.set(live.id,Date.now()-31_000);
   await refreshAccountRead();
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已断开');
   connectionCaptureOverride.delete(live.id);
   await refreshAccountRead();
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 连接中');
   await refreshAccountRead();
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
   await context.setOffline(true);
   await page.evaluate(()=>dispatchEvent(new Event('offline')));
   await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 网络中断，状态待确认');
   await expect(connectivity('实盘')).toHaveAttribute('data-state','waiting');
   assert.deepEqual(errors,[]);
   console.log('MT4 connection and stale snapshot acceptance passed: stale overview dims, refresh restores values, permission stays separate, 30s offline threshold, two-snapshot recovery, connection issue and app offline');
   return;
  }
  if(process.env.MOBILE_ORDER_REVIEW){
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'订单',exact:true}).click();
   await trade.locator('.trading-order-row').filter({hasText:'EURUSD'}).first().click();
   await dialog().getByRole('button',{name:'平仓',exact:true}).click();
   await dialog().getByLabel('手数').fill('0.10');
   await dialog().getByRole('button',{name:/下一步/}).click();
   for(const [label,value] of [['最大点差','0.00030'],['最大成交偏离','0.00020'],['单步风险上限 USD','200'],['账户累计风险上限 USD','400']])
    await dialog().getByLabel(label,{exact:true}).fill(value);
   await dialog().getByRole('button',{name:'保存并审阅'}).click();
   await expect(dialog()).toContainText('成交后停用 1 条退出、1 条加仓规则');
   const confirm=dialog().getByRole('button',{name:'确认提交到模拟账户'});
   await expect(confirm).toBeDisabled();
   await expect(dialog().locator('.manual-review')).toContainText('预计剩余0.10 手');
   await screens('orderReview');
   const impact=dialog().getByRole('checkbox',{name:'已核对计划影响'});
   await expect(impact).not.toBeChecked();
   await impact.check();
   await expect(impact).toBeChecked();
   await expect(confirm).toBeEnabled();
   assert(!requests.some(r=>r.path.endsWith('/approve')||r.path.endsWith('/commands')));
   assert.deepEqual(errors,[]);
   return;
  }
  if(process.env.MOBILE_INITIAL_ONLY){
   page.setDefaultTimeout(9000);
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.getByRole('button',{name:'新建交易计划'}).click();
   const button=name=>dialog().getByRole('button',{name});
   const fill=async pairs=>{for(const [label,value]of pairs)await dialog().getByLabel(label,{exact:true}).fill(value);};
   await button(/即时交易/).click();
   await fill([['手数','0.10'],['市价参考','1.10010'],['止损','1.09000']]);
   await dialog().getByText(/成交后管理（可选）/).click();
   if(process.env.MOBILE_COMBO_TEMPLATE){
    await button('从我的模板添加').click();
    await button(/组合示例/).click();
    await expect(dialog().getByLabel('加仓触发值')).toHaveValue('1.3');
    await expect(dialog().getByLabel('加仓止损')).toHaveValue('');
    await expect(dialog().getByLabel('整组退出 R（可选）')).toHaveValue('3');
   }else{
    await button('添加持仓规则').click();
    await fill([['触发值','1']]);
    await dialog().getByLabel('同向加仓一次').check();
   }
   await fill([['加仓触发值','1.3'],['加仓手数','0.05'],['加仓止损','1.102'],['组风险上限（USD）','200'],
     ['加仓有效小时','10'],['整组退出 R（可选）','3']]);
   await button(/下一步/).click();
   await fill([['最大点差','0.0003'],['最大成交偏离','0.0002'],['单步风险上限 USD','200'],['账户累计风险上限 USD','400']]);
   await button('保存并审阅').click();
   await expect(dialog()).toContainText('组上限 200 USD');
   await shot('initial-review');
   await button('确认提交到模拟账户').click();
   await button('查询同一请求').waitFor();
   const previews=()=>requests.filter(r=>r.path.endsWith('/preview')).length;
   const beforeRetry=previews();
   await button('查询同一请求').click();
   await expect(dialog()).toContainText('入场已受理');
   const attempts=requests.filter(r=>r.path.endsWith('/apply'));
   assert.equal(attempts.length,2);
   assert.deepEqual(attempts[0].body,attempts[1].body);
   assert.equal(previews(),beforeRetry);
   assert.equal(requests.filter(r=>r.path.endsWith('/commands')).length,0);
   assert.deepEqual(errors,[]);
   console.log('Initial combined plan passed');
   return;
  }
  if(process.env.MOBILE_TICKET_LAYOUT){
   page.setDefaultTimeout(8000);
   account.snapshot.orders[0].open_time="2026-12-14 14:09";
   account.snapshot.orders.push({ticket:"77",symbol:"EURUSD",order_type:"sell_stop",lots:"0.03",status:"pending",
    open_price:"1.09200",sl:"1.09500",tp:"0",open_time:"2026-12-14 10:00",expected_order_hash:"c".repeat(64)});
   await page.goto("http://127.0.0.1:"+server.address().port+"/m/trading");
   await trade.getByRole("tab",{name:"订单",exact:true}).click();
   for(const pending of [false,true]){
    await trade.locator(pending?'[data-trading-group="pending"] button':'[data-trading-group="position"] button').first().click();
    await expect(dialog()).toHaveAccessibleName(pending?"EURUSD · 卖出突破 0.03 手":"EURUSD · 卖出 0.10 手");
    await expect(dialog().locator(".ticket-risk")).toContainText(pending?"当前报价 1.09540":"+1.50R");
    await expect(dialog().locator(".ticket-risk")).toContainText(pending?"9.00 USD":"30.00 USD");
    await expect(dialog().getByRole("button",{name:pending?"撤单":"查看计划",exact:true})).toBeVisible();
    await screens(pending?"ticket-pending":"ticket-live");
    await dialog().getByRole("button",{name:pending?"撤单":"调整规则",exact:true}).click();
    if(!pending)await expect(page).toHaveURL(/edit/);
    await close();
   }
   assert.deepEqual(errors,[]);
   console.log("Order detail layout passed");
   return;
  }
  if (process.env.MOBILE_RELEASE_ONLY) {
   page.setDefaultTimeout(7000);
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.locator('.plan-list button').first().click();
   await dialog().getByRole('button',{name:'计划管理',exact:true}).click();
   await expect(dialog().getByRole("button",{name:"管理持仓",exact:true})).toBeVisible();
   await expect(dialog().getByRole("button",{name:/过程记录|交易思路与版本/})).toHaveCount(0);
   await expect(dialog().locator(".plan-management-groups button").nth(1)).toHaveText("调整计划");
   await screens("plan-management");
   await shot("plan-management");
   await dialog().getByRole("button",{name:"管理持仓",exact:true}).click();
   await expect(dialog().locator("h1")).toContainText("管理持仓");
   await close();
   await dialog().getByRole("button",{name:"计划管理",exact:true}).click();
   await expect(dialog().getByRole("button",{name:"解除托管",exact:true})).toBeVisible();
   await dialog().getByRole('button',{name:'解除托管',exact:true}).click();
   await expect(dialog()).toContainText('停止退出');
   await expect(dialog()).toContainText('SL 1.1001');
   await shot('release'); await screens('release');
   await dialog().getByRole('button',{name:'确认解除托管'}).click();
   await expect.poll(()=>plan.state).toBe('released');
   assert.equal(requests.filter(r=>r.path==='/api/trading/commands').length,0);
   assert.deepEqual(errors,[]);
   console.log('Mobile release passed');
   return;
  }
  if ((process.env.MOBILE_TRANSFER_ONLY || process.env.MOBILE_SCALE_ONLY || process.env.MOBILE_PLAN_LAYOUT_ONLY)) {
   page.setDefaultTimeout(7000);
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await screens('list');
   await trade.locator('.plan-list button').first().click();
   const button=name=>dialog().getByRole('button',{name});
   if(process.env.MOBILE_PLAN_LAYOUT_ONLY){
    const identity=planPage.locator('.trading-plan-subtitle .trading-account-name');
    await expect(identity.locator('.trading-account-broker')).toHaveText(account.identity.broker);
    await expect(identity.locator('.trading-account-login')).toHaveText(account.display_login);
    await expect(identity.locator('[data-kind=mode]')).toContainText('模拟');
    await expect(identity.locator('.trading-channel')).toHaveAttribute('data-enabled','true');
    const assertIdentityLines=async()=>{
     const geometry=await identity.evaluate(el=>{
      const broker=el.querySelector('.trading-account-heading').getBoundingClientRect();
      const details=el.querySelector('.trading-account-details').getBoundingClientRect();
      return {separate:broker.bottom<=details.top+1,overflow:el.scrollWidth<=el.clientWidth+1};
     });
     assert(geometry.separate&&geometry.overflow,'account identity stays on two lines: '+JSON.stringify(geometry));
    };
    await assertIdentityLines();
    await shot('plan-header-identity');
    await button('计划管理').click();
    await button('管理持仓').click();
    const holdings=dialog().getByRole('region',{name:'关联券商订单'});
    await expect(holdings.locator('.holding-total')).toContainText('+45.00');
    await expect(holdings.locator('.holding-total')).toContainText('1 笔 · 0.20 手');
    await expect(button('批量转交')).toHaveCount(0);
    await shot('plan-positions-layout');
    for(const [width,font,theme] of [[320,14,'light'],[375,14,'light'],[412,14,'dark'],[375,21,'dark']]){
     await page.setViewportSize({width,height:width===320?640:width===412?915:812});
     await page.evaluate(({font,theme})=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=font+'px';},{font,theme});
     const subtitle=planPage.locator('.trading-plan-subtitle > span:last-child:not(.trading-account-name)');
     assert.equal(await subtitle.evaluate(el=>getComputedStyle(el).whiteSpace),'nowrap',
      'secondary plan pages keep the heading explanation on one line');
     await shot('plan-positions-'+width+'-'+font+'-'+theme);
    }
    assert.deepEqual(errors,[]);
    console.log('Plan identity and holdings layout passed at 320/375/412px, light/dark and 150% text.');
    return;
   }
   if(process.env.MOBILE_OVERVIEW_ONLY){
    if(process.env.MOBILE_PAGED_PLAN){
     await button(/管理持仓.*有效止损/).click();
     await button(/查看订单/).click();
     await expect(dialog().getByRole('button',{name:'转交管理'})).toBeEnabled();
     await dialog().getByRole('button',{name:'转交管理'}).click();
     await expect(dialog().locator('.holding-list button[aria-pressed=true]')).toContainText('#12345678');
     assert(requests.some(r=>r.query.order_offset==='200'));
     assert.deepEqual(errors,[]);
     console.log('Plan to ticket 201 and transfer passed');
     return;
    }
    if(process.env.MOBILE_MULTI){
     await screens('multi');
     await button(/管理持仓.*有效止损/).click();
     const holdings=dialog().getByRole('region',{name:'关联券商订单'});
     await expect(holdings).toContainText('3 笔 · 0.30 手');
     await expect(holdings).toContainText('来源计划 · other');
     await expect(holdings).toContainText('外部持仓');
     await expect(holdings).toContainText('+50.00');
     await shot('multi-holdings');
     await holdings.locator('.plan-source-group').filter({hasText:'外部持仓'}).locator('summary').click();
     await expect(holdings.getByText('接管 1R')).toBeVisible();
     assert.deepEqual(errors,[]);
     return;
    }
    if(process.env.MOBILE_VERSIONS_ONLY){
     await button(/交易思路与版本/).click();
     await expect(dialog().locator(".version-idea")).toHaveText(plan.spec.idea);
     await expect(dialog().locator(".version-card > button")).toHaveCount(1);
     await screens("version-history");
     await dialog().locator(".version-card > button").click();
     await expect(page).toHaveURL(/event.*revision-1/);
     await close();
     await dialog().locator(".version-card > details > summary").first().click();
     await expect(dialog().locator("summary").filter({hasText:"规则模板"})).toBeVisible();
     assert.deepEqual(errors,[]);
     if(process.env.MOBILE_TEMPLATE_SOURCE){
       await dialog().locator("summary").filter({hasText:"规则模板"}).click();
       await button(/保存或管理模板/).click();
       await expect(dialog()).toContainText("保存已批准版本 v2");
       await dialog().getByLabel("模板名称").fill("沿用批准规则");
       await dialog().locator(".recipe-modules").getByRole("button",{name:"保护"}).click();
       await button("保存模板").click();
       await expect(dialog()).toContainText("沿用批准规则 · v1 已保存");
     }
     console.log("Version history passed");
     return;
    }
    if(process.env.MOBILE_GUARD_PROJECTION){
     const protection=dialog().locator(".rule button").filter({hasText:"保护"}).first();
     await expect(protection).toContainText("原成交柱保护");
     await expect(protection).toContainText("保留原止损");
     await protection.click();
     await expect(dialog()).toContainText("H1 · 只收紧一次");
     await expect(dialog()).toContainText("成交柱高点 + 0.3 × ATR14");
     await expect(dialog()).toContainText("原成交柱保护 · v1");
     await expect(dialog().locator(".rule-detail-action")).toHaveText("查看关联订单");
     await shot("original-guard");
     await page.goBack();
     await button(/过程记录/).click();
     const rows=dialog().getByRole("button",{name:/已提交保护止损/});
     await expect(rows).toHaveCount(2);
     for(const [index,expected] of ["终端已回执，等待券商快照","券商已确认"].entries()){
      await rows.nth(index).click();
      const evidence=dialog().locator(".plan-rule-evidence");
      await expect(evidence).toContainText("无 ATR 缓冲");
      await expect(evidence).toContainText("柱高 1.10100");
      await expect(evidence).toContainText(expected);
      if(!index)await expect(evidence).not.toContainText("券商已确认");
      await shot("guard-evidence-"+index);
      await page.goBack();
     }
     assert.deepEqual(errors,[]);
     console.log("Legacy guard remains read-only against the actual holding");
     return;
    }
    if(process.env.MOBILE_RULE_DETAILS){
     for(const name of ["入场","保护","加仓","平仓"]){
      await dialog().locator(".rule button").filter({hasText:name}).first().click();
      await expect(dialog().locator("h1")).toHaveText(name+"规则");
      await expect(dialog()).toContainText("风险基准");
      await expect(dialog()).toContainText("0.00300");
      await expect(dialog()).toContainText("+1.50R");
      await shot("rule-"+name);
      await screens("rule-"+name);
      await dialog().locator(".rule-detail-action").click();
      if(name==="入场" || name==="保护") await expect(page.getByRole("dialog").last()).toContainText("12345678");
      if(name==="平仓") await expect(dialog().getByPlaceholder("例如 2")).toBeVisible();
      if(name==="加仓"){
        const choice=dialog().getByRole('checkbox',{name:'同向加仓一次'});
        await expect(choice).toBeVisible();
        await expect(choice).not.toBeChecked();
      }
      await close();
      await close();
     }
     assert.deepEqual(errors,[]);
     console.log("All four rule details passed");
     return;
    }
    await expect(dialog()).toContainText('平原仓 50%');
    await expect(dialog()).toContainText('平仓 0.05 手');
    const identity = planPage.locator('.trading-plan-subtitle .trading-account-name');
    await expect(identity.locator('.trading-account-broker')).toHaveText(account.identity.broker);
    await expect(identity.locator('.trading-account-login')).toHaveText(account.display_login);
    await expect(identity.locator('[data-kind=currency]')).toBeVisible();
    assert(await identity.evaluate(el => {
     const broker = el.querySelector('.trading-account-heading').getBoundingClientRect();
     const details = el.querySelector('.trading-account-details').getBoundingClientRect();
     return broker.bottom <= details.top && details.right <= el.parentElement.getBoundingClientRect().right + 1;
    }), 'the plan title is followed by a two-line account identity');
    await screens('main');
    await context.setOffline(true);await page.evaluate(()=>dispatchEvent(new Event('offline')));
    await expect(dialog()).toContainText('上次记录');
    await expect(dialog()).toContainText('快照止损');
    await screens('offline');
    account.blockers=['SNAPSHOT_STALE'];
    await context.setOffline(false);await page.evaluate(()=>dispatchEvent(new Event('online')));
    await expect(dialog()).not.toContainText('快照待更新');
    await screens('stale');
    account.blockers=[];
    await expect(dialog()).toContainText('有效止损',{timeout:16000});
    await expect(planPage).toBeVisible();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(nav).toBeHidden();
    const mainURL = page.url();
    const detailReads = () => requests.filter(r => r.path === '/api/trading/plans/plan-fixture').length;
    const readsBeforeNavigation = detailReads();
    const top = await planScroll.evaluate(el => { el.scrollTop = 30; return el.scrollTop; });
    await button(/下一步/).evaluate(el => el.click());
    await expect(page).toHaveURL(/\/rule\?/);
    await expect(dialog()).toContainText('风险基准止损');
    await page.goBack();
    await expect(page).toHaveURL(mainURL);
    await expect.poll(() => planScroll.evaluate(el => el.scrollTop)).toBe(top);
    assert.equal(detailReads(), readsBeforeNavigation, 'rule navigation reuses the plan detail');
    await button(/过程记录/).click();
    await expect(dialog().getByText('值守时间线',{exact:true})).toBeVisible();
    const timelineURL=page.url();
    await page.reload();
    await expect(page).toHaveURL(timelineURL);
    await expect(dialog().getByText('值守时间线',{exact:true})).toBeVisible();
    await screens('timeline');
    await dialog().getByRole('button',{name:/保留原止损/}).click();
    await expect(dialog()).toContainText('候选价没有收紧风险');
    await expect(dialog()).toContainText('取价方向 当时未记录 · ATR14 当时未记录');
    await expect(dialog()).not.toContainText(/柱高|柱低|向上取整|向下取整/);
    if(process.env.MOBILE_PARITY)await screens('proof');else await shot('timeline-proof');
    const back=()=>page.evaluate(()=>window.dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
    await back();
    await expect(page).toHaveURL(/\/timeline$/);
    await back();
    await expect(page).toHaveURL(mainURL);
    await button(/管理持仓.*有效止损/).click();
    await expect(dialog().getByRole('region',{name:'关联券商订单'})).toBeVisible();
    await expect(dialog()).toContainText('0.00300');
    await expect(button('批量转交')).toHaveCount(0);
    await expect(dialog().getByRole('button',{name:'过程记录',exact:true})).toHaveCount(0);
    await shot('positions-review');
    await screens('positions');
    await dialog().getByRole('region',{name:'关联券商订单'}).getByRole('button').first().click();
    await expect(dialog()).toContainText('修改');
    await expect(dialog().locator('.ticket-risk')).toContainText('30.00 USD');
    await expect(dialog().locator('.ticket-risk')).toContainText('+1.50R');
    await screens('ticket');
    const reduced=dialog().locator('.ticket-risk dl div').filter({hasText:'已降低风险'});
    await expect(reduced).toContainText('30.00 USD');
    if(!process.env.MOBILE_PARITY){
     const managed=account.snapshot.orders[0];
     Object.assign(managed,{sl:'1.10300',lots:'0.05'});
     await expect(reduced).toContainText('15.00 USD',{timeout:18000});
     managed.sl='1.10100';
     await expect(reduced).toContainText('25.00 USD',{timeout:18000});
     Object.assign(managed,{sl:'1.10000',lots:'0.10'});
    }
    await back();
    await expect(dialog().getByRole('region',{name:'关联券商订单'})).toBeVisible();
    await close();
    await button(/交易思路与版本/).click();
    await expect(dialog().getByRole('heading',{name:'交易思路',exact:true})).toBeVisible();
    await expect(dialog().getByRole('heading',{name:'版本记录'})).toBeVisible();
    await shot('versions');
    await screens('versions');
    await expect(dialog()).toContainText('保存或管理模板');
    if(process.env.MOBILE_PARITY){
     await back();
     await close();
     await trade.getByRole('tab',{name:'订单',exact:true}).click();
     await screens('orders');
     await trade.getByRole('tab',{name:'历史',exact:true}).click();
     await expect(trade.locator('.archive-realized')).toContainText('+116.00');
     await expect(trade.locator('.archive-day').first()).toContainText('+23.00');
     await screens('history');
     await trade.getByRole('button',{name:'筛选历史记录',exact:true}).click();
     await screens('historyFilter');
    }
    const cold = await context.newPage();
    const origin = new URL(mainURL).origin;
    await cold.goto(origin+'/m/trading?account=demo-fixture&plan=plan-fixture&command=missing');
    await expect(cold).toHaveURL(/\/event\?command=missing$/);
    await expect(cold.getByText('未找到关联凭证')).toBeVisible();
    const backCold=cold.getByRole('button',{name:'返回',exact:true});
    await backCold.click();
    await expect(cold).toHaveURL(mainURL);
    await backCold.click();
    await expect(cold.getByRole('tab',{name:'计划',exact:true})).toHaveAttribute('aria-selected','true');
    await cold.goto(origin+'/m/trading/plan/live-fixture/plan-fixture');
    await expect(cold.getByText('计划不可用，请核对账户授权。')).toBeVisible();
    await expect(cold.locator('.trading-plan-page')).not.toContainText(plan.spec.title);
    await cold.close();
    assert.deepEqual(errors,[]);
    console.log('Plan overview passed');
    return;
   }
   await button('计划管理').click();
   await button('管理持仓').click();
   await button('转交管理').click();
   await expect(dialog().getByText('交给谁管理')).toBeVisible();
   await button('取消全选').click();
   await expect(button(/审阅交接 · 0 笔/)).toBeDisabled();
   await button('全选').click();
   await screens('transfer-picker');
   await dialog().getByText('计划设置与持仓规则').click();
   if(process.env.MOBILE_SCALE_ONLY){
    await dialog().getByLabel('同向加仓一次').check();
    for(const [label,value] of [['加仓触发值','1.3'],['加仓手数','0.05'],['加仓止损','1.102'],['组风险上限','80'],
        ['加仓有效小时','10'],['整组退出 R','3'],['最大点差','0.0003'],['最大偏差','0.0002'],['单笔风险','100'],['账户风险','400']])
      await dialog().getByLabel(label).fill(value);
    await shot('scale-editor'); await screens('scale-editor');
   }
   if(!process.env.MOBILE_SCALE_ONLY){
    await expect(dialog().getByLabel('最大点差')).toHaveCount(0);
    await button('添加持仓规则').click();
    await dialog().getByLabel('触发值').fill('3');
    await screens('transfer');
   }
   await button(/审阅交接 · 1 笔/).click();
   await expect(dialog()).toContainText('已完成 · Bid');
   await expect(dialog()).toContainText('沿用 · Bid');
   if(process.env.MOBILE_SCALE_ONLY){
    await expect(dialog()).toContainText('同向加仓 0.05 手');
    await expect(dialog()).toContainText('预计最大新增风险 57 USD');
    await expect(dialog()).toContainText('整组平仓');
    await shot('scale-review'); await screens('scale-review');
   }else {
    await expect(dialog()).toContainText('将停用 · 整组退出');
    await expect(button('批准并启用管理')).toBeDisabled();
    await dialog().getByLabel('我已核对并同意停用上述规则').check();
    await shot('handoff-carry');
   }
   await button('批准并启用管理').click();
   await expect.poll(()=>plan.state).toBe('transferred');
   assert.equal(requests.filter(r=>r.path==='/api/trading/commands').length,0);
   assert.deepEqual(errors,[]);
   console.log('Mobile transfer passed');
   return;
  }
  if (process.env.MOBILE_DRAFT_RECOVERY) {
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.locator('.trading-plan-row').first().click();
   const button=name=>dialog().getByRole('button',{name,exact:true});
   await button('批准并立即入场').click();
   await expect(dialog().getByRole('alert')).toContainText('请先更新报价');
   await button('更新报价').click();
   await expect(dialog()).toContainText('已更新至 v2');
   await expect(dialog()).toContainText('1.095');
   await expect(button('批准并立即入场')).toBeEnabled();
   await screens('reprice');
   await button('归档草稿').click();
   await page.getByRole('alertdialog').getByRole('button',{name:'取消',exact:true}).click();
   await expect(button('归档草稿')).toBeInViewport();
   await button('归档草稿').click();
   await page.getByRole('alertdialog').getByRole('button',{name:'确认归档',exact:true}).click();
   await expect(dialog()).toContainText('已归档');
   assert(!requests.some(r=>r.path.endsWith('/apply')||r.path.endsWith('/approve')||r.path.endsWith('/commands')));
   assert.deepEqual(errors,[]);
   console.log('Mobile draft quote refresh and archive passed');
   return;
  }
  if (process.env.MOBILE_HANDOFF_ONLY) {
   page.setDefaultTimeout(7000);
   if(process.env.MOBILE_CROSS_TEMPLATE_ONLY){
     const halfA={id:'half',rule_id:'exit-a',module:'exit',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'2'},
       intent:{action:'close',symbol:'EURUSD',rule_version:'v1',position_step:'p1',original_fraction:'0.5',
         max_spread:'0.0003',max_deviation:'0.0002',max_loss_usd:'100'}};
     const guardB={id:'guard',rule_id:'guard-b',module:'protection',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1'},
       intent:{action:'modify',symbol:'EURUSD',rule_version:'v1',position_step:'p2',sl_policy:'entry_break_even_v1',
         max_spread:'0.0003',max_deviation:'0.0002',max_loss_usd:'100'}};
     const orderA={...account.snapshot.orders[0],ticket:'12345678',lots:'0.20',sl:'1.10010',
       position:{position_id:'pos-a',manager_plan_id:'plan-a',managed_version:1,source_plan_id:'plan-a',
         initial_sl:'1.09000',original_lots:'0.20',generation:2}};
     const orderB={...orderA,ticket:'12345679',lots:'0.10',sl:'1.10010',
       position:{position_id:'pos-b',manager_plan_id:'plan-a',managed_version:1,source_plan_id:'plan-a',
         initial_sl:'1.09000',original_lots:'0.10',generation:2}};
     const specA={...spec,schema_version:2,title:'EURUSD 原计划 A',positions:{p1:'pos-a',p2:'pos-b'},steps:[halfA,guardB]};
     const planA={...plan,id:'plan-a',state:'active',version:1,approved_version:1,spec:specA,approved_spec:specA,
       broker_review:{...review,quantity_difference:{},protection_conflicts:{},unresolved_commands:[],next_steps:[],orders:[orderA,orderB]},
       watch:{status:'managing',filled:true,entry:'1.10010',initial_sl:'1.09000',lots:'0.30'},
       conditions:[{step_id:'p1',version:1,evidence:{position_id:'pos-a',anchor:orderA}},
         {step_id:'p2',version:1,evidence:{position_id:'pos-b',anchor:orderB}}],commands:[],timeline:[]};
     account.snapshot.orders=[orderA,orderB];account.plans=[planA];
     await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
     await trade.getByRole('tab',{name:'计划',exact:true}).click();
     await trade.getByRole('button',{name:/原计划 A/}).first().click();
     await dialog().getByRole('button',{name:'计划管理',exact:true}).click();
     await dialog().getByRole('button',{name:/转交管理/}).click();
     await dialog().locator('.transfer-options summary').click();
     await dialog().getByRole('button',{name:'从我的模板添加'}).click();
     await dialog().getByRole('button',{name:/跨目标示例/}).click();
     await expect(dialog().getByRole('combobox',{name:'绑定模板目标 holding1'})).toContainText('12345678');
     await expect(dialog().getByRole('combobox',{name:'绑定模板目标 holding2'})).toContainText('12345679');
     await expect(dialog().getByRole('button',{name:/跨目标示例/})).toHaveAttribute('aria-pressed','true');
     await screens('template-binding');
     await dialog().getByRole('button',{name:'绑定并套用模板'}).click();
     await dialog().getByRole('button',{name:/盘中价格 ≤/}).click();
     const exitEditor=page.getByRole('region',{name:'编辑平仓规则'});
     await exitEditor.getByLabel('触发值').fill('1.09');
     await exitEditor.getByRole('button',{name:'完成',exact:true}).click();
     await dialog().getByRole('button',{name:/审阅交接 · 2 笔/}).click();
     await expect(dialog()).toContainText('交接时不发券商指令');
     await expect(dialog()).toContainText('沿用');
     assert.deepEqual(errors,[]);
     console.log('Cross-target template binding flow passed');
     return;
   }
   if(process.env.MOBILE_ADD_TEMPLATE_ONLY){
     const halfA={id:'half',rule_id:'exit-a',module:'exit',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'2'},
       intent:{action:'close',symbol:'EURUSD',rule_version:'v1',position_step:'p1',original_fraction:'0.5',
         max_spread:'0.0003',max_deviation:'0.0002',max_loss_usd:'100'}};
     const orderA={...account.snapshot.orders[0],ticket:'12345678',lots:'0.20',sl:'1.10010',
       position:{position_id:'pos-a',manager_plan_id:'plan-a',managed_version:1,source_plan_id:'plan-a',
         initial_sl:'1.09000',original_lots:'0.20',generation:2}};
     const specA={...spec,schema_version:2,title:'EURUSD 原计划 A',positions:{p1:'pos-a'},steps:[halfA]};
     const planA={...plan,id:'plan-a',state:'active',version:1,approved_version:1,spec:specA,approved_spec:specA,
       broker_review:{...review,quantity_difference:{},protection_conflicts:{},unresolved_commands:[],next_steps:[],orders:[orderA]},
       watch:{status:'managing',filled:true,entry:'1.10010',initial_sl:'1.09000',lots:'0.20'},
       conditions:[{step_id:'p1',version:1,evidence:{position_id:'pos-a',anchor:orderA}}],commands:[],timeline:[]};
     account.snapshot.orders=[orderA];account.plans=[planA];
     await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
     await trade.getByRole('tab',{name:'计划',exact:true}).click();
     await trade.getByRole('button',{name:/原计划 A/}).first().click();
     await dialog().getByRole('button',{name:'计划管理',exact:true}).click();
     await dialog().getByRole('button',{name:/转交管理/}).click();
     await dialog().locator('.transfer-options summary').click();
     await dialog().getByRole('button',{name:'从我的模板添加'}).click();
     await dialog().getByRole('button',{name:/加仓示例/}).click();
     await expect(dialog().getByRole('combobox',{name:'绑定模板目标 holding1'})).toContainText('12345678');
     await dialog().getByRole('button',{name:'绑定并套用模板'}).click();
     await expect(dialog().getByLabel('加仓手数')).toBeVisible();
     for(const [label,value] of [['加仓触发值','1.104'],['加仓手数','0.05'],['加仓止损','1.102'],
       ['组风险上限（USD）','120'],['加仓有效小时','10'],['最大点差','0.0003'],['最大偏差','0.0002'],
       ['账户风险上限（USD）','400'],['单笔风险上限（USD）','10']])
      await dialog().getByLabel(label,{exact:true}).fill(value);
     await dialog().getByRole('button',{name:/审阅交接 · 1 笔/}).click();
     await expect(dialog()).toContainText('交接时不发券商指令');
     await expect(dialog()).toContainText('同向加仓 0.05 手');
     await expect(dialog()).toContainText('要求原仓已保本');
     assert.deepEqual(errors,[]);
     console.log('Single add template binding flow passed');
     return;
   }
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'订单',exact:true}).click();
   await trade.locator('.trading-order-row').filter({hasText:/buy 0\.2/}).click();
   const button=name=>dialog().getByRole('button',{name});
   await button('托管').click();
   await expect(button(/#12345678/)).toHaveAttribute('aria-pressed','true');
   await button(/#12345679/).click();
   const group=dialog().getByLabel(/归为同一次交易机会/);
   await expect(group).not.toBeChecked();
   if(process.env.MOBILE_GROUP_EXTERNAL)await group.check();
   await shot('handoff-select');
   await screens('join');
   if(process.env.MOBILE_PARITY && !process.env.MOBILE_GROUP_EXTERNAL && !process.env.MOBILE_CONFLICT && !process.env.MOBILE_TEMPLATE_ONLY){
     const halfA={id:'half',rule_id:'exit-a',module:'exit',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'2'},
       intent:{action:'close',symbol:'EURUSD',rule_version:'v1',position_step:'p1',original_fraction:'0.5',
         max_spread:'0.0003',max_deviation:'0.0002',max_loss_usd:'100'}};
     const guardB={id:'guard',rule_id:'guard-b',module:'protection',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1'},
       intent:{action:'modify',symbol:'EURUSD',rule_version:'v1',position_step:'p2',sl_policy:'entry_break_even_v1',
         max_spread:'0.0003',max_deviation:'0.0002',max_loss_usd:'100'}};
     const orderA={...account.snapshot.orders[0],ticket:'12345678',lots:'0.20',sl:'1.10010',
       position:{position_id:'pos-a',manager_plan_id:'plan-a',managed_version:1,source_plan_id:'plan-a',
         initial_sl:'1.09000',original_lots:'0.20',generation:2}};
     const orderB={...orderA,ticket:'12345679',lots:'0.10',sl:'1.10010',
       position:{position_id:'pos-b',manager_plan_id:'plan-fixture',managed_version:1,source_plan_id:'plan-fixture',
         initial_sl:'1.09000',original_lots:'0.10',generation:1}};
     const specA={...spec,schema_version:2,title:'EURUSD 原计划 A',positions:{p1:'pos-a'},steps:[halfA]};
     const planA={...plan,id:'plan-a',state:'active',version:1,approved_version:1,spec:specA,approved_spec:specA,
       broker_review:{...review,quantity_difference:{},protection_conflicts:{},unresolved_commands:[],next_steps:[],orders:[orderA]},
       watch:{status:'managing',filled:true,entry:'1.10010',initial_sl:'1.09000',lots:'0.20'},
       conditions:[{step_id:'p1',version:1,evidence:{position_id:'pos-a',anchor:orderA}}],commands:[],timeline:[]};
     const specB={...spec,schema_version:2,title:'EURUSD 目标计划 B',positions:{p2:'pos-b'},steps:[guardB]};
     Object.assign(plan,{state:'active',version:1,approved_version:1,spec:specB,approved_spec:specB,
       broker_review:{...review,quantity_difference:{},protection_conflicts:{},unresolved_commands:[],next_steps:[],orders:[orderB]},
       watch:{status:'managing',filled:true,entry:'1.10010',initial_sl:'1.09000',lots:'0.10'},
       conditions:[{step_id:'p2',version:1,evidence:{position_id:'pos-b',anchor:orderB}}],commands:[],timeline:[]});
     account.snapshot.orders=[orderA,orderB];
     account.plans=[planA,plan];
     await page.reload();
     await trade.getByRole('tab',{name:'计划',exact:true}).click();
     await trade.getByRole('button',{name:/原计划 A/}).first().click();
     await dialog().getByRole("button",{name:/#12345678/}).first().click();
     await dialog().getByRole('button',{name:'转交管理'}).first().click();
     await dialog().getByRole('button',{name:/目标计划 B/}).click();
     await screens("transfer-existing");
     await dialog().getByRole('button',{name:/审阅交接/}).click();
     await expect(dialog()).toContainText('交接时不发券商指令');
     await expect(dialog()).toContainText(/原计划 A[\s\S]*目标计划 B/);
     await expect(dialog()).toContainText('沿用');
     await screens('reviewTransfer');
     assert.equal(requests.filter(r=>r.path==='/api/trading/commands').length,0);
     assert.deepEqual(errors,[]);
     console.log('Mobile A to B handoff review passed');
     return;
   }
   if(process.env.MOBILE_TEMPLATE_ONLY){
     await button('从我的模板添加').click();
     await button(/保本示例/).click();
     await expect(dialog().getByLabel('触发值')).toHaveValue('1.5');
     await shot('template-expanded');
   }else await button('添加持仓规则').click();
   await expect(dialog().getByLabel('最大点差')).toHaveCount(0);
   await expect(dialog().getByLabel('单笔风险上限')).toHaveCount(0);
   await dialog().getByLabel('触发值').fill('1');
   await button(/审阅交接 · 2 笔/).click();
   if(process.env.MOBILE_CONFLICT){
    await expect(dialog().getByRole('alert')).toContainText('持仓管理权已变化');
    await expect(button('批准并启用管理')).toHaveCount(0);
    await screens('conflict');
    assert(!requests.some(r=>r.path.endsWith('/apply')||r.path.endsWith('/commands')));
    assert.deepEqual(errors,[]);
    return;
   }
   await expect(dialog()).toContainText('交接时不发券商指令');
   await expect(dialog()).toContainText(process.env.MOBILE_GROUP_EXTERNAL?'新接管持仓归入同一交易组':'新接管持仓逐笔建组');
   await shot('handoff-review');
   await screens('reviewTransfer');
   await button('批准并启用管理').click();
   await expect.poll(()=>plan.approved_version).toBe(1);
   assert.equal(requests.filter(r=>r.path==='/api/trading/commands').length,0);
   assert.deepEqual(errors,[]);
   console.log('Mobile handoff passed');
   return;
  }
  if (process.env.MOBILE_AMENDMENT_ONLY) {
   page.setDefaultTimeout(6000);
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.locator('.plan-list button').first().click();
   const button = name => dialog().getByRole('button',{name,exact:true});
   if(process.env.MOBILE_RENEWAL_ONLY){
    await expect(button('核对后归档')).toHaveCount(0);
    await button('继续管理').click();
    await dialog().getByLabel('从现在起管理几小时').fill('1');
    await button('审阅修改').click();
    await expect(dialog()).toContainText('余仓 0.12 手');
    await button('批准并应用').click();
    await expect(button('批准并应用')).toHaveCount(0);
    await expect.poll(()=>plan.approved_version).toBe(2);
    console.log('Expired external holdings renewed with original positions');
    return;
   }
   await expect(trade.locator('[data-trading-group="attention"]')).toContainText('待安排管理');
   await expect(dialog()).toContainText('入场已完成');
   await expect(dialog()).toContainText('仅券商止损');
   await expect(button('激活批准计划')).toHaveCount(0);
   await screens('solo');
   await expect(button('调整计划')).toHaveCount(0);
   await button('计划管理').click();
   await button('管理持仓').click();
   await expect(dialog().locator("h1")).toContainText("管理持仓");
   await expect(dialog()).not.toContainText('来源待核对');
   await close();
   await button("计划管理").click();
   await button('调整计划').click();
   await dialog().getByRole('button',{name:/成交柱保护 · H4/}).click();
   const guardFrame=dialog().getByRole('combobox',{name:'确认 K 线周期'});
   await guardFrame.click();
   await page.getByRole('option',{name:'M1',exact:true}).click();
   await expect(guardFrame).toContainText('M1');
   await expect(dialog().getByLabel('成交后第几次收盘')).toHaveValue('1');
   await dialog().getByRole('button',{name:'删除规则 1'}).click();
   await button('从我的模板添加').click();
   await dialog().getByRole('button',{name:/保本示例/}).click();
   await dialog().getByLabel('触发值',{exact:true}).fill('1.10750');
   await dialog().getByLabel('保护止损价',{exact:true}).fill('1.10020');
   await page.goBack();
   await expect(page.getByRole('alertdialog')).toContainText('放弃未保存的修改');
   await page.getByRole('alertdialog').getByRole('button',{name:'继续编辑'}).click();
   await expect(dialog().getByLabel('保护止损价',{exact:true})).toHaveValue('1.10020');
   await expect(dialog().locator('.amend-modules .plan-editor-trigger')).toHaveCount(2);
   await dialog().locator('[data-module="exit"] .plan-editor-trigger').click();
   await dialog().getByPlaceholder('例如 2').fill('2');
   await shot('amend');
   await screens('editRules');
   await button('审阅修改').click();
   await expect(dialog()).toContainText('平仓手数与余仓');
   await close();
   await button('审阅修改').click();
   await button('返回调整').click();
   const exitRule=dialog().locator('.trading-step').filter({has:page.getByLabel('原仓百分比',{exact:true})});
   const protectionRule=dialog().locator('.trading-step').filter({has:page.getByLabel('保护止损价',{exact:true})});
   await expect(protectionRule.getByLabel('触发值',{exact:true})).toHaveValue('1.10750');
   await protectionRule.getByLabel('触发值',{exact:true}).fill('1.10900');
   await button("盈利达到 R 2 · 按原仓比例平仓").click();
   await exitRule.getByLabel('触发值',{exact:true}).fill('2.5');
   await button("完成").click();
   await button('审阅修改').click();
   await expect(dialog()).toContainText('生效后即可执行');
   await button('返回调整').click();
   await button('盈利达到 R 2.5 · 按原仓比例平仓').click();
   await expect(exitRule.getByLabel('触发值',{exact:true})).toHaveValue('2.5');
   await button("完成").click();
   await button('审阅修改').click();
   await shot('review');
   await expect(dialog().locator('.amend-changes')).toContainText('原仓 50%');
   await screens('reviewRules');
   await button('批准并应用').click();
   await expect(button('核对批准结果')).toBeVisible();
   await close();
   await page.reload();
   await expect(planPage).toBeVisible();
   await button('核对批准结果').click();
   await expect(button('核对批准结果')).toBeVisible();
   await button('核对批准结果').click();
   if(process.env.MOBILE_AMENDMENT_CONFLICT) {
    await expect(dialog().getByRole('alert')).toContainText('持仓已变化，请重新审阅');
    await expect(button('返回调整')).toBeVisible();
    await expect(button('核对批准结果')).toHaveCount(0);
    assert.equal(plan.approved_version,1);
    assert.equal(requests.filter(r=>r.path.endsWith('/apply')).length,2);
    assert.deepEqual(errors,[]);
    console.log('Mobile recovered amendment conflict passed');
    return;
   }
   await expect.poll(()=>plan.approved_version).toBe(4);
   await expect(dialog().locator('.plan-amend')).toHaveCount(0);
   assert.equal(requests.filter(r=>r.path.endsWith('/apply')).length,1);
   assert.equal(requests.filter(r=>r.path.endsWith('/requests/lookup')).length,1);
   assert.deepEqual(errors,[]);
   console.log('Mobile amendment passed');
   return;
  }
  if (process.env.MOBILE_PLAN_UI_ONLY || process.env.MOBILE_ENTRY_DIVIDERS_ONLY || process.env.MOBILE_EXIT_PICKER_ONLY) {
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   if (!process.env.MOBILE_ENTRY_DIVIDERS_ONLY && !process.env.MOBILE_EXIT_PICKER_ONLY) {
    await expect(trade.locator('.trading-assets')).toBeVisible();
   await expect(trade.locator('.trading-overview-status')).toContainText('数据未完整');
   await expect(trade.locator('.trading-runtime-summary button').first()).toContainText(/≥\d+/);
   await expect(trade.locator('.trading-runtime-summary button').nth(1)).toContainText('1');
   const overviewOrder=await trade.locator('.trading-panel-scroll').evaluate(el=>Array.from(el.querySelectorAll('.trading-assets,.trading-runtime-summary,.equity-history[aria-label="权益趋势"],.monthly-pnl,.trading-attention-summary')).map(node=>node.className));
   assert.deepEqual(overviewOrder,['trading-assets','trading-runtime-summary','equity-history','monthly-pnl equity-history','trading-attention-summary']);
   for(const theme of ['light','dark']) for(const width of [320,375,412]) for(const font of [14,21]) {
    await page.setViewportSize({width,height:812});
    await page.evaluate(({theme,font})=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=font+'px';},{theme,font});
    await shot('overview-'+theme+'-'+width+'-'+font);
   }
   await page.setViewportSize({width:375,height:812});
   await page.evaluate(()=>{document.querySelector('.mobile-app').dataset.theme='light';document.documentElement.style.fontSize='14px'});
   }
   const pagedPlanInfo=account.page;
   account.page={...pagedPlanInfo,next_plan_offset:null};
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.getByRole('button',{name:'新建交易计划',exact:true}).click();
   await expect(dialog()).toHaveAccessibleName('新建交易计划');
   await expect(dialog().locator('.trading-account-name')).toHaveCount(0);
   const entryRows = dialog().locator('.trading-entry-group > button.trading-entry-row');
   await expect(entryRows).toHaveCount(3);
   await expect(dialog()).toContainText('模拟 · 71028456');
   await expect(entryRows.nth(2)).toHaveCSS('border-top-width', '1px');
   await expect(entryRows.nth(0)).toHaveCSS('border-top-width', '0px');
   await expect(entryRows.nth(1)).toHaveCSS('border-top-width', '1px');
   await expect(entryRows.nth(1)).toHaveCSS('border-top-style', 'solid');
   if (process.env.MOBILE_ENTRY_DIVIDERS_ONLY) {
    for (const width of [375, 412]) for (const theme of ['light', 'dark']) {
     await page.setViewportSize({width, height:812});
     await page.evaluate(value => document.querySelector('.mobile-app').dataset.theme = value, theme);
     await shot(`entry-dividers-${width}-${theme}`);
    }
    await close();
    dual = true;
    await trade.getByRole('button', {name:/选择交易账户/}).click();
    const accountRows = dialog().locator('.trading-account-choice');
    await expect(accountRows).toHaveCount(2);
    await expect(accountRows.nth(1)).toHaveCSS('border-top-width', '1px');
    assert.deepEqual(errors, []);
    console.log('New-plan entry and account drawer separators passed in light and dark themes at 375px and 412px.');
    return;
   }
   const editor = page.locator('.plan-entry-page');
   await screens('new');
   await dialog().getByRole('button',{name:/^已有持仓/}).click();
   await expect(dialog()).toHaveAccessibleName('托管已有持仓');
   await expect(dialog().getByRole('combobox',{name:'品种与方向'})).toContainText('EURUSD 多');
   await expect(dialog().locator('.holding-list')).toContainText('#12345678');
   await screens('new-holdings');
   await expect(dialog().locator('.holding-list')).toBeVisible();
   await expect(dialog().getByRole('button',{name:/审阅交接 · 0 笔/})).toBeDisabled();
   await close();
   await trade.getByRole('button',{name:'新建交易计划',exact:true}).click();
   await dialog().getByRole('button',{name:/^新建计划/}).click();
   await expect(editor).toHaveAccessibleName('新建计划');
   if (process.env.MOBILE_EXIT_PICKER_ONLY) {
    await editor.locator('[data-module="exit"] .plan-editor-trigger').click();
    await editor.getByRole('button',{name:'添加平仓规则'}).click();
    await page.getByRole("combobox",{name:"平仓类型"}).click();
    await page.getByRole("option",{name:"价格",exact:true}).click();
    await editor.getByRole('combobox',{name:'触发条件'}).click();
    await page.getByRole('option',{name:'盘中价格 ≥',exact:true}).click();
    await editor.getByRole('button',{name:'从图表取价'}).click();
    await expect(dialog()).toContainText('EURUSD · 图表取价');
    await dialog().getByRole('combobox',{name:'取价方式'}).click();
    await page.getByRole('option',{name:'开盘价',exact:true}).click();
    await expect(dialog()).toContainText('选中价格 · 1.10010');
    await dialog().getByRole('button',{name:'使用此价格'}).click();
    await expect(editor.getByLabel('触发值')).toHaveValue('1.10010');
    assert.equal(requests.filter(request=>request.path==='/api/market-data/composites/composite-fixture/chart').length,1);
    let refreshes=0;
    await page.route('**/composite-fixture/chart?*', async route=>{
      refreshes++;
      const end=Math.floor(Date.now()/60000)*60000;
      await route.fulfill({json:{bars:[{start:end-14400000,end,source_confirmed:true,session_conflict:refreshes===1,open:'1.10',high:'1.11',low:'1.09',close:'1.10'}]}});
    });
    await editor.getByRole('button',{name:'从图表重新选价'}).click();
    await expect(dialog()).toContainText('该柱时段冲突');
    await expect(dialog().getByRole('button',{name:'使用此价格'})).toBeDisabled();
    assert.deepEqual(errors,[]);
    await page.evaluate(()=>{
      Object.defineProperty(document,'hidden',{configurable:true,value:true});
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await expect(dialog()).toContainText('仅供查看');
    await page.evaluate(()=>{
      delete document.hidden;
      document.dispatchEvent(new Event('visibilitychange'));
    });
    await expect(dialog().getByRole('button',{name:'使用此价格'})).toBeEnabled();
    assert.equal(refreshes,2);
    console.log('Price exit chart selection passed with exact OHLC price capture');
    return;
   }
   await expect(editor.locator('.plan-editor-trigger[aria-expanded="false"]')).toHaveCount(4);
   await shot('plan-composer');
   await screens('plan-composer');
   await editor.locator('[data-module="entry"] .plan-editor-trigger').click();
   await expect(editor.getByLabel('挂单目标价')).toBeVisible();
   await screens('editEntry');
   await editor.getByRole('button',{name:'返回计划列表',exact:true}).click();
   await expect(editor).toHaveCount(0);
   await trade.getByRole('button',{name:'新建交易计划',exact:true}).click();
   await dialog().getByRole('button',{name:/^新建计划/}).click();
   await expect(editor).toHaveAccessibleName('新建计划');
   await editor.locator('[data-module="entry"] .plan-editor-trigger').click();
   await editor.getByRole('button',{name:'回撤捕捉',exact:true}).click();
   await editor.getByRole('combobox',{name:'周期'}).click();
   await page.getByRole('option',{name:'M1',exact:true}).click();
   await expect(editor).toContainText('M1 仅用于模拟账户快速验收');
   // Selecting M1 dirties the draft, so closing should exercise the discard
   // confirmation rather than leaving the browser test blocked on the sheet.
   await editor.getByRole('button', { name: '返回计划列表', exact: true }).click();
   await page.getByRole('alertdialog').getByRole('button', { name: '放弃修改', exact: true }).click();
   await expect(editor).toHaveCount(0);
   await expect(trade.getByRole('heading',{name:/需要处理/})).toBeVisible();
   await expect(trade.getByRole('heading',{name:/正在值守/})).toBeVisible();
   await expect(trade.getByRole('heading',{name:/已结束/})).toContainText('1');
   await expect(trade.locator('.plan-list > details')).toHaveCount(0);
   await expect(trade.locator('.plan-list > section').first().locator('.plan-status')).toHaveText(['回执待核对','待核对','待批准','入场已暂停']);
   await expect(trade.getByRole('button',{name:/XAUUSD/})).toContainText('H4');
   await expect(trade.getByRole('button',{name:'更多计划',exact:true})).toHaveCount(0);
   for(const theme of ['light','dark']) for(const width of [320,375,412]) for(const font of [14,21]) {
    await page.setViewportSize({width,height:812});
    await page.evaluate(({theme,font})=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=font+'px';},{theme,font});
    await shot('plan-list-'+theme+'-'+width+'-'+font);
   }
   await trade.getByRole('button',{name:/USDJPY/}).click();
   await expect(dialog().getByRole('region',{name:'计划状态'})).toContainText('回执待核对');
   await expect(dialog().getByRole('button',{name:'核对原指令'})).toBeInViewport();
   await expect(dialog().getByText(/先在 MT4 核对当前订单和历史/)).toBeVisible();
   await dialog().getByRole('button',{name:'核对原指令'}).click();
   await expect(dialog()).toContainText('原指令与回执');
   await expect(dialog()).toContainText('command-unknown');
   await expect(dialog().getByRole('button',{name:/重发|重新发送/})).toHaveCount(0);
   await close();
   await screens('unknown');
   const planBack = close;
   const openProcess = () => dialog().getByRole('button',{name:/过程记录/}).click();
   const openVersions = () => dialog().getByRole('button',{name:/交易思路与版本/}).click();
   await openProcess();
   await expect(dialog()).toHaveAccessibleName('过程记录');
   await expect(dialog().getByRole('heading',{name:'值守时间线'})).toBeVisible();
   const timeline=dialog().locator('.plan-watch-progress');
   await expect(timeline.locator('li')).toHaveCount(3);
   await expect(timeline).toContainText('加仓已成交');
   await expect(timeline).toContainText('#34709701 · 0.01 手 @ 1.43659');
   await expect(timeline).not.toContainText('scale_updated');
   await expect(timeline.locator('li').first()).toContainText('交易结果未知');
   await expect(timeline).toContainText(/最近检查与评估|最近检查/);
   await expect(timeline).toContainText('核对当前指令后继续检查');
   await expect(dialog().getByText('券商对账',{exact:true})).toHaveCount(0);
   await expect(dialog().getByText('执行记录',{exact:true})).toHaveCount(0);
   await expect(dialog().locator('.plan-process-links > .group')).toHaveCount(2);
   await shot('plan-watch-events-timeline');
   await planBack();
   for(const theme of ['light','dark']) for(const width of [320,375,412]) for(const font of [14,21]) {
    await page.setViewportSize({width,height:812});
    await page.evaluate(({theme,font})=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=font+'px';},{theme,font});
    await planScroll.evaluate(el=>{el.scrollTop=0});
    await shot('plan-detail-'+theme+'-'+width+'-'+font);
   }
   await close();
   const groupedPlan=account.plans.find(p=>p.id==='watching-fixture');
   groupedPlan.broker_review.orders=[{...account.snapshot.orders[0],ticket:'7001',symbol:'EURUSD',order_type:'sell',lots:'0.10',open_price:'1.10000',sl:'1.10300',profit:'45.00',commission:'0',swap:'0',status:'position'}];
   await trade.getByRole('button',{name:/XAUUSD/}).click();
   if(process.env.MOBILE_SCALE_DETAIL){
     await expect(dialog()).toContainText('超限不可执行');
     assert.equal(requests.filter(r=>r.path==='/api/trading/scale/estimate').at(-1).body.ticket,'7001');
     await dialog().getByText(/加仓 0 \/ 2 次/).click();
     await expect(dialog()).toContainText('#7001 · 参考仓');
     await dialog().getByText(/上次参考价/).click();
     await expect(dialog()).toContainText('阴线 · 实体 1');
     await dialog().getByText(/上次参考价/).evaluate(el=>el.scrollIntoView({block:'center'}));
     await shot('scale-active');
     console.log('active scale review passed');
     return;
   }
   await dialog().getByRole('button',{name:/过程记录/}).click();
   const groupedTimeline=dialog().locator('.plan-watch-progress');
   await expect(groupedTimeline.locator('li').first()).toHaveCount(1);
   await expect(groupedTimeline.locator('li').first()).toContainText('平仓 0.07 手 · 2 笔');
   await expect(groupedTimeline.locator('li').first()).toContainText('Ask ≤ 1.04000');
   await expect(groupedTimeline.locator('li').first()).toContainText(/最近检查/);
   await expect(groupedTimeline.locator('li').first()).toContainText(/最近评估/);
   await expect(groupedTimeline.locator('li').first()).toContainText('持续监控，行情或计划事件到达后检查');
   await page.setViewportSize({width:375,height:812});
   await page.evaluate(()=>{document.querySelector('.mobile-app').dataset.theme='light';document.documentElement.style.fontSize='14px';});
   await shot('plan-watch-group-timeline');
   await groupedTimeline.locator('li').first().getByRole('button').click();
   await expect(page).toHaveURL(/\/rules$/);
   await expect(dialog()).toContainText('watch-exit-a');
   await expect(dialog()).toContainText('watch-exit-b');
   await close();
   await close();
   await close();
   groupedPlan.broker_review.orders=[];
   const protection=account.plans.find(p=>p.id==='protect-fixture');
   const confirmed=protection.timeline.pop();
   protection.watch.protection_status='sent';
   protection.conditions[0].evidence.protection_status='sent';
   await trade.getByRole('button',{name:/EURUSD 保护计划/}).click();
   await expect(dialog().locator('.plan-sheet-facts dd').filter({hasText:'1.094'}).locator('small')).toHaveText('等待券商确认');
   await close();
   protection.timeline.push(confirmed);
   protection.watch.protection_status='done';
   protection.conditions[0].evidence.protection_status='done';
   await trade.getByRole('button',{name:/EURUSD 保护计划/}).click();
   const status=dialog().getByRole('region',{name:'计划状态'});
   await expect(status).toContainText('确认突破柱保护');
   await expect(status).toContainText('18:00');
   const brokerOrders=dialog().getByRole('region',{name:'关联券商订单'});
   await expect(brokerOrders.getByRole('button',{name:/#12345678/})).toContainText('SL 1.09 · TP 1.12');
   await expect(dialog().locator('.plan-sheet-facts dd').filter({hasText:'1.094'}).locator('small')).toHaveText('已确认');
   await openProcess();
   await expect(timeline).toContainText('挂单已成交');
   await timeline.getByText('保护止损已确认',{exact:true}).click();
   await expect(dialog()).toContainText('柱高 1.0934 · ATR14 0.002');
   await expect(dialog()).toContainText('按最小报价单位向上取整至 1.094');
   await expect(dialog()).toContainText('保护行情修订 36');
   await expect(dialog()).toContainText('券商已确认止损 1.094');
   await shot('protection');
   await planBack();
   await planBack();
   await brokerOrders.getByRole('button',{name:/#12345678/}).click();
   await expect(dialog()).toHaveAccessibleName(/· .* 手$/);
   await page.evaluate(()=>dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
   await expect(status).toContainText('确认突破柱保护');
   await close();
   await trade.getByRole('button',{name:/AUDUSD/}).click();
   await expect(timeline).toHaveCount(0);
   await expect(status).toContainText('已有持仓的管理规则继续有效');
   await expect(status).toContainText('平仓 0.06 手');
   await screens('paused');
   await expect(dialog().getByRole('button',{name:'恢复新增入场'})).toBeInViewport();
   await close();
   await trade.getByRole('button',{name:/USDCAD/}).click();
   await expect(dialog().getByRole('button',{name:'状态说明：已平仓'})).toBeVisible();
   await openProcess();
   await expect(timeline).toContainText('计划已完成');
   await planBack();
   await expect(status).toContainText('+8.00');
   await expect(status).toContainText('2 次退出');
   await expect(status).not.toContainText('888,888');
   await screens('finished');
   await status.getByRole('button',{name:/USDCAD · #41/}).first().click();
   await expect(dialog()).toHaveAccessibleName('计划关联订单详情');
   await expect(dialog()).toContainText('成交图表时区待核对');
   await dialog().getByLabel('复盘行情').selectOption('two');
   await dialog().getByLabel('券商时区').selectOption('UTC');
   await expect(dialog()).toContainText('无可用确认柱');
   await close();
   async function chartRoundTrip(symbol){
    await dialog().getByRole('button',{name:'K 线复盘'}).click();
    await expect(page.locator('.trade-canvas')).toHaveAttribute('data-markers','2');
    await expect(page.locator('.trade-actions')).toHaveCount(0);
    await page.evaluate(()=>dispatchEvent(new Event('mw-mobile-back',{cancelable:true})));
    await expect(page.locator('.trade-view')).toHaveCount(0);
    await dialog().getByRole('button',{name:'查看成交图表'}).click();
    if(chartResourcesAvailable)await expect(page.getByRole('button',{name:'重新定位成交'})).toHaveAttribute('aria-pressed','true',{timeout:30000});
    if(chartResourcesAvailable){
     await expect.poll(()=>page.evaluate(()=>MW_TEST_WIDGET.activeChart().getAllShapes().length)).toBe(5);
     if(symbol==='EURUSD')await screens('chart');
    }
    await page.getByRole('button',{name:'返回历史订单'}).click();
    await settle();
    await expect(dialog()).toHaveAccessibleName('计划关联订单详情');
    await expect(dialog()).toContainText(symbol);
    await expect(dialog().getByRole('button',{name:'查看成交图表'})).toBeEnabled();
   }
   await status.getByRole('button',{name:/USDCAD · #41/}).last().click();
   await chartRoundTrip('USDCAD');
   await close();
   await expect(status).toContainText('+8.00');
   await close();
   await expect(dialog()).toHaveCount(0);
   const draft=account.plans[0], active=account.plans[2];
   account.plans=[...account.plans,...Array.from({length:20-account.plans.length},(_,i)=>({...active,id:`page-one-${i}`}))];
   account.page=pagedPlanInfo;
   await page.reload();
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await expect(trade.locator('.trading-plan-row')).toHaveCount(21);
   await expect(trade.getByRole('button',{name:'更多计划',exact:true})).toHaveCount(0);
   await expect(trade.getByRole('button',{name:/第二页/})).toBeVisible();
   await expect(trade.getByText(/自动刷新已暂停/)).toHaveCount(0);
   await expect.poll(()=>requests.filter(r=>r.path==='/api/trading/plans'&&r.query.plan_offset==='20').length,
    {timeout:20_000}).toBeGreaterThanOrEqual(1);
   await expect(trade.getByRole('button',{name:/第二页/})).toHaveCount(1);
   assert(!requests.some(r=>r.path==='/api/trading/commands'));
   const draftOrder={...account.snapshot.orders[0],ticket:'12345678',symbol:'EURUSD',lots:'0.20',open_price:'1.10010',sl:'1.09000'};
   const draftApproved={...spec,schema_version:2,title:'EURUSD 已批准入场',steps:[
    {...spec.steps[0],module:'entry'},
    {id:'guard',rule_id:'guard-old',module:'protection',after:'entry',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1'},
     intent:{...intent,action:'modify',position_step:'entry',sl_policy:'entry_break_even_v1',max_spread:'0.00030',max_deviation:'0.00020',max_loss_usd:'200'}}]};
   const draftCandidate={...draftApproved,title:'EURUSD 待批准修改',steps:[...draftApproved.steps,
    {id:'reduce',module:'exit',after:'entry',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'2'},
     intent:{...intent,action:'close',position_step:'entry',original_fraction:'0.5',lots:undefined,max_spread:'0.00030',max_deviation:'0.00020',max_loss_usd:'200'}}]};
   const pendingRevision={...active,id:'old',version:2,approved_version:1,state:'active',
    spec:draftCandidate,approved_spec:draftApproved,
    broker_review:{...review,quantity_difference:{},protection_conflicts:{},unresolved_commands:[],next_steps:[],orders:[draftOrder]},
    watch:{status:'managing',filled:true,entry:'1.10010',initial_sl:'1.09000',lots:'0.20',next:'Ask ≤ 1.09400 · 减仓'},
    managed_positions:[{position_id:'p1',ticket:'12345678',source_plan_id:'old',original_lots:'0.20',initial_sl:'1.09000',risk_basis:'entry',
      tickets:[{ticket:'12345678',opened:'2026-02-01 10:00:00'}],
      assignments:[{plan_id:'old',version:1,generation:1,started_at:Date.UTC(2026,1,1,10),ended_at:null}],
      manager_plan_id:'old',manager_version:1,manager_generation:1,manager_started_at:Date.UTC(2026,1,1,10)}],
    conditions:[{step_id:'entry',version:2,evidence:{position_id:'p1',anchor:draftOrder,entry:'1.10010',initial_sl:'1.09000',lots:'0.20'}}],
    rules:[{step_id:'guard',module:'protection',ticket:'12345678',label:'保本',entry:'1.10010',initial_sl:'1.09000',level:'1.10010',side:'Bid',
      comparison:'≥',state:'completed',quote:'1.09550',observed_at:Date.now(),price_places:5}],
    timeline:[{id:'approved-v1',kind:'plan_approved',observed_at:Date.now()-60000,payload:{version:1}}]};
   account.plans=[
    {...active,id:'wait',supervision:{status:'waiting',reason:'QUOTE_STALE'}},
    {...active,id:'pending',supervision:{status:'pending',next_action:'等待券商回执'}},
    {...active,id:'manual',watch:{status:'needs_review'}},
    pendingRevision,
    {...active,id:'new-state',state:'future_state'},
    {...active,id:'archived',state:'archived',supervision:undefined,watch:undefined},
    {...active,id:'expired',state:'expired',supervision:undefined,watch:undefined},
    {...active,id:'legacy-unknown',state:'completed',supervision:undefined,watch:undefined,
     commands:[{id:'old-command',state:'unknown',payload:intent}]},
   ];
   account.page=null;
   await page.reload(); await trade.getByRole('tab',{name:'计划',exact:true}).click();
   const sections=trade.locator('.plan-list > section');
   await expect(sections.first().locator('.plan-status')).toHaveText(['回执待核对','待核对','结局待核对','待核对','修改待批准']);
   await expect(sections.first()).toContainText('当前批准版本 v1');
   await expect(sections.nth(1).locator('.plan-status')).toHaveText(['已挂单','等待回执']);
   await expect(sections.nth(1)).toContainText('等待有效报价');
   await expect(trade.locator('.plan-collapsible')).toHaveCount(0);
   if(process.env.MOBILE_PARITY){
    await sections.nth(1).getByRole('button',{name:/等待有效报价/}).first().click();
    await expect(dialog()).toContainText('等待');
    await close();
   }
   await sections.first().getByRole('button',{name:/v2 待批准/}).click();
   await expect(status).toContainText('v2 待批准 · 当前批准版本 v1');
   await screens('draft');
   await openVersions();
   await expect(dialog()).toHaveAccessibleName('交易思路与版本');
   await expect(dialog().locator('summary').filter({hasText:'当前批准的规则'})).toContainText('v1');
   await planBack();
   await expect(status).toContainText('v2 待批准 · 当前批准版本 v1');
   await close();
   account.plans=[draft];
   await page.reload(); await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await expect(trade.getByRole('heading',{name:/正在值守/})).toHaveCount(0);
   await expect(trade.locator('.plan-collapsible')).toHaveCount(0);
   await trade.getByRole('button',{name:/EURUSD 审批计划/}).click();
   await expect(dialog().locator('.oms-overview .hero')).toBeVisible();
   await expect(dialog().locator('.plan-watch-progress')).toHaveCount(0);
   await expect(dialog().locator('.plan-sheet-facts')).toContainText('400 USD');
   await expect(dialog().locator('.plan-sheet-facts')).toContainText('初始止损');
   await expect(dialog().locator('.plan-sheet-facts')).toContainText('部分平仓');
   await expect(dialog().getByRole('button',{name:'批准当前版本'})).toBeInViewport();
   await dialog().getByRole('button',{name:'批准当前版本'}).click();
   const activate=dialog().getByRole('button',{name:'激活批准计划'});
   await expect(activate).toBeVisible();
   assert.deepEqual(requests.filter(r=>r.method==='POST' && r.path.startsWith('/api/trading/')).map(r=>r.path),
    ['/api/trading/preview','/api/trading/approve']);
   for (const [label,control] of [['激活批准计划','activate'],['暂停新增入场','pause_entries'],['恢复新增入场','activate'],['停止动态管理','stop_management'],['核对后归档','archive']]) {
    const inManagement=['pause_entries','stop_management'].includes(control);
    if(inManagement) await dialog().getByRole('button',{name:'计划管理'}).click();
    const request=page.waitForRequest(r=>r.url().endsWith('/api/trading/control'));
    await dialog().getByRole('button',{name:label,exact:true}).click();
    const body=(await request).postDataJSON();
    assert.equal(body.control,control); assert.equal(body.account_id,account.id);
    assert.equal(body.plan_id,plan.id); assert.equal(body.version,1); assert(body.idempotency_key);
    await settle();
    if(inManagement) await close();
    if(control==='stop_management'){
     await expect(status).toContainText('OMS 已停止动态管理');
     await expect(dialog().locator('.oms-overview .hero')).toBeVisible();
     await screens('stopped');
    }
   }
   assert(!requests.some(r=>r.path==='/api/trading/commands'));
   await close();
   const expiredSpec={...draft.spec,expires_at:Date.now()-60000};
   const expiredDraft={...draft,id:'expired-draft',version:4,state:'draft',approved_version:null,approved_spec:null,
    spec:{...expiredSpec,title:'过期的 EURUSD 草稿'}};
   const expiredStopped={...draft,id:'expired-stopped',state:'stopped',approved_version:1,version:1,approved_spec:expiredSpec,
    spec:{...expiredSpec,title:'已到期的 USDCAD 验收'},watch:{status:'needs_review'},
    commands:[{id:'rejected-open',step_id:'entry',payload:{...intent,symbol:'USDCAD'},state:'rejected'}]};
   account.plans=[expiredDraft,expiredStopped];
   await page.reload(); await trade.getByRole('tab',{name:'计划',exact:true}).click();
   const beforeArchive=requests.length;
   for(const [item,label,action,voided] of [
    [expiredDraft,'草稿已过期','归档草稿',false],[expiredStopped,'券商拒绝了入场','作废并归档',true],
   ]){
    await trade.getByRole('button',{name:new RegExp(item.spec.title)}).click();
    await expect(dialog()).toContainText(label);
    await expect(dialog().getByRole('button',{name:/批准当前版本|批准并|恢复动态管理|激活批准计划/})).toHaveCount(0);
    const archive=dialog().getByRole('button',{name:action,exact:true});
    await expect(archive).toBeInViewport();
    const request=page.waitForRequest(r=>r.url().endsWith('/api/trading/control'));
    await archive.click();
    if(voided) await page.getByRole('alertdialog').getByRole('button',{name:'作废并归档',exact:true}).click();
    const body=(await request).postDataJSON();
    assert.equal(body.control,'archive'); assert.equal(body.plan_id,item.id);
    assert.equal(body.archive_reason,voided?'voided':undefined);
    assert.equal(body.version,item.approved_version ?? item.version);
    await expect(status).toContainText('已归档');
    await close();
   }
   assert.deepEqual(requests.slice(beforeArchive).filter(r=>r.method==='POST'&&r.path.startsWith('/api/trading/')).map(r=>r.path),
    ['/api/trading/control','/api/trading/control']);
   account.plans=[]; await page.reload(); await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await expect(trade.getByText('暂无交易计划',{exact:true})).toBeVisible();
   await expect(trade.locator('.trading-plan-empty svg')).toHaveClass(/lucide-circle-check/);
   await expect(trade.locator('.trading-plan-empty button')).toHaveCount(0);
   await screens('empty');
   plan.spec={...spec,title:'EURUSD 审批计划'};
   account.plans=[plan];
   archiveRows=[{id:'c'.repeat(64),account_id:account.id,ticket:'41',kind:'closed',side:'buy',symbol:'EURUSD',lots:'0.01',opened:'2026-02-01 10:00:00',ended:'2026-02-02 10:00:00',profit:'6',commission:'-1',swap:'0',sources:['bridge']}];
   await page.reload(); await trade.getByRole('tab',{name:'历史',exact:true}).click();
   const writesBeforeHistory=requests.filter(r=>r.method==='POST'&&r.path.startsWith('/api/trading/')).length;
   await trade.getByRole('button',{name:'按计划',exact:true}).click();
   await expect(trade.getByText('1 个计划 · 3 笔')).toBeVisible();
   await expect(trade.getByText(/笔未关联/)).toHaveCount(0);
   await expect(trade.locator('.plan-history-card').first()).toContainText('EURUSD 审批计划');
   await screens('plans');
   for(const theme of ['light','dark']) for(const width of [320,375,412]) for(const font of [14,21]) {
    await page.setViewportSize({width,height:812});
    await page.evaluate(({theme,font})=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=font+'px';},{theme,font});
    await shot('plan-history-'+theme+'-'+width+'-'+font);
   }
   await page.setViewportSize({width:375,height:812});
   const historyRequestCount=()=>requests.filter(r=>r.path==='/api/trading/history/plans').length;
   await expect(trade.getByRole('button',{name:'更多计划历史',exact:true})).toHaveCount(0);
   await expect(trade.locator('.plan-history-card')).toHaveCount(3);
   await expect(trade.locator('.plan-history-card').first()).toContainText('已完成核对');
   const noFill=trade.locator('.plan-history-card').filter({hasText:'USDJPY 未触发计划'});
   await expect(noFill).toContainText('到期未成交');
   await expect(noFill).toContainText('无成交');
   // Return to the top before testing pull-to-refresh.
   await trade.locator('.mobile-tabs-carousel > .overflow-hidden').evaluate(el=>{el.scrollTop=0;});
   const beforeRefresh=historyRequestCount();
   const refreshResponse=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/trading/history/plans'&&r.ok());
   await pull(); await refreshResponse;
   assert(historyRequestCount()>beforeRefresh,'pull refresh reloads plan history');
   assert.equal(requests.filter(r=>r.path==='/api/trading/history/plans')[beforeRefresh].query.cursor,'0','refresh returns to first plan-history page');
   await expect(trade.locator('.plan-history-card')).toHaveCount(3);
   await expect.poll(()=>requests.filter(r=>r.path==='/api/trading/history/plans').slice(beforeRefresh).map(r=>r.query.cursor)).toEqual(['0','20']);
   await context.setOffline(true); await page.evaluate(()=>dispatchEvent(new Event('offline')));
   const offlineRequestCount=historyRequestCount(); await settle();
   assert.equal(historyRequestCount(),offlineRequestCount,'offline transition does not request plan history');
   await context.setOffline(false); await page.evaluate(()=>dispatchEvent(new Event('online')));
   await trade.locator('.plan-history-open').first().click();
   await expect(dialog()).toContainText('止损移至保本');
   await screens('replay');
   await dialog().getByRole('button',{name:/EURUSD · #41/}).first().click();
   await expect(dialog()).toHaveAccessibleName('计划关联订单详情');
   await expect(dialog()).toContainText('EURUSD');
   await chartRoundTrip('EURUSD');
   await close();
   await openProcess();
   await expect(page).toHaveURL(/\/timeline$/);
   await close();
   await expect(dialog()).toContainText('EURUSD 审批计划');
   await close();
   await expect(trade.getByRole('tab',{name:'历史',exact:true})).toHaveAttribute('aria-selected','true');
   assert(requests.some(r=>r.path==='/api/trading/history/plans'&&r.query.account_id===account.id));
   assert.equal(requests.filter(r=>r.method==='POST'&&r.path.startsWith('/api/trading/')).length,writesBeforeHistory);
   await trade.getByRole('tab',{name:'概览',exact:true}).click();
   await context.setOffline(true);await page.evaluate(()=>dispatchEvent(new Event('offline')));
   const assets = trade.getByRole('region',{name:'账户资金'});
   await expect(assets).toHaveAttribute('data-stale','true');
   await expect(assets).toContainText('10,000.00');
   await expect(trade.locator('.trading-overview-status')).toHaveCount(0);
   await expect(trade.locator('.trading-runtime-summary button').first()).toContainText('—');
   await context.setOffline(false);await page.evaluate(()=>dispatchEvent(new Event('online')));
   await expect(trade.locator('.trading-assets[data-stale]')).toHaveCount(0);
   archivedVisible=true;
   await page.reload();
   await trade.getByRole('button',{name:/选择交易账户/}).click();
   await dialog().getByRole('button',{name:/展开单独账户/}).click();
   await dialog().getByRole('radio',{name:/2012 年起，已归档/}).click();
   await expect(trade.locator('.trading-archive-overview')).toContainText('账户已归档');
   await expect(trade.locator('.trading-archive-overview')).toContainText('实时值守、持仓和挂单不可用');
   for(const theme of ['light','dark']) for(const width of [320,375,412]) {
    await page.setViewportSize({width,height:812});
    await page.evaluate(t=>{document.querySelector('.mobile-app').dataset.theme=t;document.documentElement.style.fontSize='21px'},theme);
    await shot('overview-archive-'+theme+'-'+width);
   }
   await page.setViewportSize({width:375,height:812});
   await page.evaluate(()=>{document.querySelector('.mobile-app').dataset.theme='light';document.documentElement.style.fontSize='14px'});
   await trade.locator('.trading-archive-overview').getByRole('button',{name:'查看历史订单与资金流水'}).click();
   await expect(trade.getByRole('tab',{name:'历史',exact:true})).toHaveAttribute('aria-selected','true');
   await expect(trade.locator('.archive-list-row').first()).toContainText('EURUSD');
   await screens('archive');
   assert.deepEqual(errors,[]);
   console.log('Mobile trading plan UI and linked history acceptance passed');
   return;
  }
  if (process.env.MOBILE_MANAGE_ONLY) {
   page.setDefaultTimeout(7000);
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.getByRole('button',{name:/新建交易计划/}).click();
   await dialog().getByRole('button',{name:/持仓托管/}).click();
   await expect(dialog()).toHaveAccessibleName('选择要托管的持仓');
   await dialog().getByRole('button',{name:/EURUSD.*订单 #12345678/}).click();
   await expect(dialog()).toHaveAccessibleName('持仓托管');
   await expect(dialog()).toContainText('#12345678');
   await dialog().getByRole('button',{name:'添加持仓规则'}).click();
   await dialog().getByLabel('触发值').fill('1');
   await shot('position-rules');
   await dialog().getByRole('button',{name:/下一步/}).click();
   for (const [id,value] of [['spread','0.00030'],['deviation','0.00020'],['loss','50'],['risk','100']])
     await dialog().locator('#trade-'+id).fill(value);
   await dialog().getByRole('button',{name:'保存并审阅'}).click();
   await expect(dialog().getByText('盈利 ≥ 1R')).toBeVisible();
   await shot('position-review');
   await dialog().getByRole('button',{name:/批准并启用/}).click();
   await expect(dialog().getByRole('status')).toContainText('计划已启用');
   assert.equal(saved.spec.attached.ticket, '12345678');
   assert.equal(saved.spec.steps[0].intent.sl_policy, 'entry_break_even_v1');
   assert.equal(requests.filter(r=>r.path === '/api/trading/commands').length, 0);
   assert.deepEqual(errors, []);
   console.log('Position management passed');
   return;
  }
  if (process.env.MOBILE_CAPTURE_ONLY) {
   const btc = process.env.MOBILE_BTC_ONLY;
   if (btc) {
     account.snapshot.instruments.push({...account.snapshot.instruments[0],symbol:'BTCUSD',tick_size:'0.1'});
     account.snapshot.quotes.BTCUSD={bid:'47300',ask:'47350',observed_at:Date.now()};
   }
   account.capture_sources = { BTCUSD:{composite_id:'mt4-btc:demo-fixture',revision_id:'btc-history',calendar:'utc'}, EURUSD: { composite_id: 'series', revision_id: 'source', calendar: 'ny17' } };
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'计划',exact:true}).click();
   await trade.getByRole('button',{name:'新建交易计划'}).click();
   await dialog().getByRole('button',{name:/条件值守/}).click();
   if (btc) {
     await dialog().getByRole('combobox',{name:'交易品种'}).click();
     await page.getByRole('option',{name:'BTCUSD',exact:true}).click();
     await expect(dialog().getByText(/点差 50 USD/)).toBeVisible();
   }
   await dialog().getByRole('combobox',{name:'订单类型'}).click();
   await page.getByRole('option',{name:'回撤做空'}).click();
   await dialog().locator('#trade-lots').fill('0.10');
   await dialog().locator('#trade-chase').fill('0.1');
   await shot('capture-entry');
   await dialog().getByRole('button',{name:/下一步/}).click();
   for (const [id,value] of [['spread','0.00030'],['deviation','0.00020'],['loss','50'],['risk','100']])
     await dialog().locator('#trade-'+id).fill(value);
   await dialog().getByRole('button',{name:'保存并审阅'}).click();
   await expect(dialog().getByText('原成交柱保护')).toBeVisible();
   await shot('capture-review');
   await dialog().getByRole('button',{name:/批准并启用/}).click();
   await expect(dialog().getByRole('status')).toContainText('计划已启用');
   if (btc) {
     assert.equal(saved.spec.steps[0].condition.capture.calendar, 'utc');
     assert.equal(saved.spec.steps[0].intent.symbol, 'BTCUSD');
   }
   assert.equal(saved.spec.steps[0].condition.capture.timeframe, 'H4');
   assert.equal(saved.spec.steps[0].intent.order_type, 'sell_stop');
   assert.equal(requests.filter(r=>r.path === '/api/trading/commands').length, 0);
   assert.equal(requests.filter(r=>r.path === '/api/trading/control')[0].body.control, 'activate');
   assert.deepEqual(errors, []);
   console.log('Mobile capture passed');
   return;
  }
  if(process.env.MOBILE_MONTHLY_ONLY){
   dual=true;archivedVisible=true;
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   const card=trade.getByRole('region',{name:'月度盈亏',exact:true});
   await expect(card.locator('.monthly-cell')).toHaveCount(12);
   assert(await card.locator('.monthly-cell').evaluateAll(els=>els.every(el=>getComputedStyle(el).borderTopWidth==='0px')),'month cells have no persistent frames');
   await expect(card.locator('.monthly-total')).toHaveText('+2,655.50');
   await expect(card.locator('.monthly-cell').nth(1)).toContainText('−600.00');
   {const levels=await card.locator('.monthly-cell[data-pnl="gain"]').evaluateAll(els=>els.map(el=>Number(el.dataset.level)));assert(levels.length>1&&Math.max(...levels)>Math.min(...levels),'annual gain magnitudes use visible heat levels');const losses=await card.locator('.monthly-cell[data-pnl="loss"]').evaluateAll(els=>els.map(el=>Number(el.dataset.level)));assert(losses.length>1&&Math.max(...losses)>Math.min(...losses),'annual loss magnitudes use visible heat levels');}
   const yearLabel=()=>card.getByRole('combobox',{name:'盈亏年度'});
   const selectYear=async year=>{await yearLabel().click();await page.getByRole('option',{name:`${year} 年`,exact:true}).click();};
   await expect(yearLabel()).toContainText('2026 年');
   await expect(card.getByRole('button',{name:'上一年度'})).toHaveCount(0);
   await expect(card.getByRole('button',{name:'下一年度'})).toHaveCount(0);
   await selectYear(2024);await expect(yearLabel()).toContainText('2024 年');
   await selectYear(2025);await expect(yearLabel()).toContainText('2025 年');
   await selectYear(2024);await expect(yearLabel()).toContainText('2024 年');
   await selectYear(2026);await expect(yearLabel()).toContainText('2026 年');
   await card.getByRole('button',{name:'已实现',exact:true}).click();
   await expect(card.locator('.monthly-cell').nth(0)).toContainText('0.00');
   await expect(card.locator('.monthly-cell').nth(1)).toContainText('+400.00');
   await card.getByRole('button',{name:'权益盈亏',exact:true}).click();
   await card.locator('.monthly-cell').first().click();
   await expect(trade.locator('.archive-list-row')).toContainText(['EURUSD','EURUSD']);
   await expect(trade.locator('.archive-day')).toHaveText(['2026年3月1日','2026年2月18日']);
   await expect(trade.locator('.archive-list-row time').first()).toContainText('23:57');
   await expect(trade.getByRole('button',{name:'清除月份筛选'})).toContainText('2026年1月');
   assert(requests.some(r=>r.path==='/api/trading/equity/monthly/orders'&&r.query.mode==='equity'&&r.query.month==='1'));
   await expect(trade.locator('.monthly-related-note')).toBeVisible();
   await trade.getByRole('button',{name:'清除月份筛选'}).click();await expect(trade.locator('.monthly-related-note')).toHaveCount(0);
   await trade.getByRole('tab',{name:'概览',exact:true}).click();
   await selectYear(2024);await expect(yearLabel()).toContainText('2024 年');
   await expect(card.locator('.monthly-caption')).toContainText('已知月份合计');
   await expect(card.locator('.monthly-cell').first()).toHaveAttribute('data-state','missing');
   await expect(card.locator('.monthly-cell').first().locator('b')).toHaveText('—');
   await expect(card.locator('.monthly-estimated')).toHaveCount(0);
   await card.getByRole('button',{name:'月度盈亏计算说明'}).click();
   await expect(dialog()).toContainText('本年度估算月份');
   await dialog().getByRole('button',{name:'关闭',exact:true}).click();
   await expect(card.locator('.monthly-cell').first()).toBeDisabled();
   monthlyFail=true;await trade.getByRole('tab',{name:'历史',exact:true}).click();await trade.getByRole('tab',{name:'概览',exact:true}).click();
   await expect(card.getByRole('alert')).toHaveCount(0);await expect(card.locator('.monthly-cell').nth(2)).toContainText('+860.00');
   monthlyFail=false;await refreshAccountRead();await expect(card.getByRole('alert')).toHaveCount(0);
   await page.reload();await expect(card.getByRole('combobox',{name:'盈亏年度'})).toContainText('2024 年');
   await trade.getByRole('button',{name:/选择交易账户/}).click();await dialog().getByRole('radio',{name:/实盘/}).click();
   await expect(card.locator('.monthly-total')).toHaveText('−120.00');
   await trade.getByRole('button',{name:/选择交易账户/}).click();await dialog().getByRole('button',{name:/展开单独账户/}).click();await dialog().getByRole('radio',{name:/2012 年起，已归档/}).click();
   await expect(card.locator('.monthly-total')).toHaveText('+2,204.00');
   await expect(card.locator('.monthly-modes')).toHaveCount(0);
   await expect(card.locator('.monthly-caption')).toContainText('原表 PL');
   await trade.getByRole('button',{name:/选择交易账户/}).click();await dialog().getByRole('radio',{name:/模拟/}).click();
   for(const theme of ['light','dark'])for(const width of [375,412])for(const font of [14,21]){
    await page.evaluate(t=>{document.querySelector('.mobile-app').dataset.theme=t},theme);
    await page.setViewportSize({width,height:812});await page.evaluate(f=>document.documentElement.style.fontSize=f+'px',font);
    await card.scrollIntoViewIfNeeded();await shot(`monthly-${theme}-${width}-${font}`);
    assert(await card.locator('[data-slot=select-value]').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'year label fits at enlarged font size');
    assert(await card.locator('.monthly-cell').evaluateAll(els=>els.every(el=>el.scrollWidth<=el.clientWidth+1&&el.clientHeight>=44)),'month cells readable, no overflow');
   }
   assert.deepEqual(errors,[]);assert.equal(requests.filter(r=>r.method!=='GET').length,0);
   console.log('Monthly P&L passed: cross-month modes, related orders, clear, years/persistence, unknown data, retry preserves values, account isolation, archive fallback, 375/412 light/dark 100/150%; no writes');return;
  }
  if(process.env.MOBILE_PNL_ONLY){
   dual=true;live.observed_at=1;live.identity={...live.identity,currency:"CHF"};account.observed_at=1;
   const base={...account.snapshot.orders[0],commission:'0',swap:'0',profit:'0'};
   account.snapshot.orders=[
    {...base,ticket:'p1',profit:'100',commission:'-2',swap:'-1'},
    {...base,ticket:'p2',order_type:'sell',profit:'-50',commission:'-1',swap:'2'},
    {...base,ticket:'p3',symbol:'XAUUSD',profit:'-20'},
    {...base,ticket:'p4',symbol:'USDCHF'},
    {...base,ticket:'p5',symbol:'UNKNOWN',profit:undefined},
    {...base,ticket:'q1',status:'pending',order_type:'buy_limit'},
    {...base,ticket:'q2',status:'pending',symbol:'NZDCAD',order_type:'buy_stop'}];
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'订单',exact:true}).click();
   const aggregate=trade.locator('.position-total strong');
   await expect(aggregate).toHaveText('+28.00');
   await expect(trade.locator('.position-summary small')).toContainText('1 笔盈亏未知');
   await expect(trade.locator('.position-ratio')).toHaveCount(0);
   const heat=trade.locator('.position-summary-open');
   const cardStyles=await heat.evaluate(el=>({radius:getComputedStyle(el).borderTopLeftRadius,background:getComputedStyle(el).backgroundColor,wrapperBackground:getComputedStyle(el.parentElement).backgroundColor,text:getComputedStyle(el).color,total:getComputedStyle(el.querySelector('.position-total strong')).color}));
   assert.equal(cardStyles.radius,'16px','position P&L card uses the standard 16px corner radius');
   assert.equal(cardStyles.background,'rgb(255, 255, 255)','position P&L card has a white fill');
   assert.equal(cardStyles.wrapperBackground,'rgba(0, 0, 0, 0)','position P&L card wrapper has no fill');
   assert.equal(cardStyles.text,'rgb(32, 37, 45)','position P&L card text is readable on white');
   assert.equal(cardStyles.total,'rgb(32, 37, 45)','position P&L total is readable on white');
   await shot('position-summary-white');
   const marketOpen=trade.getByRole('button',{name:'市价开仓',exact:true});
   await expect(marketOpen).toBeVisible();
   await marketOpen.click();
   const marketTicket = page.getByRole('region', {name:'市价开仓'});
   await expect(marketTicket.getByLabel('允许亏损 USD')).toBeVisible();
   await expect(dialog()).toHaveCount(0);
   await marketTicket.getByRole('button', {name:'返回订单'}).click();
   await heat.click();
   const total=()=>dialog().locator('.order-pnl-total > strong');
   await expect(total()).toHaveText('+28.00');
   await screens('pnl');
   await expect(dialog().locator('.order-pnl-split')).toContainText('+97.00');
   await expect(dialog().locator('.order-pnl-split')).toContainText('−69.00');
   await expect(dialog().getByRole('status')).toContainText('1 笔持仓盈亏未知');
   await expect(dialog().locator('[data-symbol=EURUSD] b')).toHaveText('+48.00');
   await expect(dialog().locator('[data-symbol=USDCHF] b')).toHaveText('0.00');
   await expect(dialog().locator('[data-symbol=UNKNOWN]')).toContainText('盈亏待补齐');
   await dialog().getByRole('button',{name:'切换为面积热力图'}).click();
   await expect(dialog().locator('.order-pnl-grid')).toHaveAttribute('data-layout','area');
   {const initialSizes=await dialog().locator('.order-pnl-tile').evaluateAll(els=>Object.fromEntries(els.map(el=>[el.dataset.symbol,el.getBoundingClientRect().height])));
   assert(initialSizes.EURUSD>=initialSizes.XAUUSD && initialSizes.XAUUSD>=initialSizes.USDCHF,'approximate area preserves P&L rank with odd symbol count');}
   await dialog().getByRole('button',{name:'筛选 EURUSD 的持仓和挂单',exact:true}).click();
   await expect(dialog()).toHaveCount(0);
   await expect(trade.locator('.trading-order-row')).toHaveCount(3);
   await expect(trade.locator('.trading-order-row')).toContainText(['EURUSD','EURUSD','EURUSD']);
   await expect(aggregate).toHaveText('+48.00');
   await expect(trade.locator('.position-breakdown')).toContainText('−49.00');
   await heat.click();await expect(total()).toHaveText('+28.00');
   await dialog().getByRole('button',{name:'NZDCAD · 1 笔',exact:true}).click();
   await expect(dialog()).toHaveCount(0);await expect(trade.locator('.trading-order-row')).toHaveCount(1);
   await expect(trade.locator('.trading-order-row')).toContainText('NZDCAD');
   await expect(aggregate).toHaveCount(0);
   await trade.getByRole('button',{name:'清除 NZDCAD 品种筛选',exact:true}).click();
   await expect(trade.locator('.trading-order-row')).toHaveCount(7);
   // Live refresh while drawer is open preserves the whole-account scope.
   await heat.click();account.snapshot.orders[0].profit='120';
   await expect(total()).toHaveText('+48.00',{timeout:16000});
   const knownOrders=account.snapshot.orders;
   account.snapshot.orders=[{...base,ticket:'unknown-only',profit:undefined}];
   await close();await pull();await heat.click();
   await expect(total()).toHaveText('未知',{timeout:10000});
   await expect(dialog().getByRole('status')).toContainText('1 笔持仓盈亏未知');
   account.snapshot.orders=knownOrders;
   await close();await pull();await heat.click();
   await expect(total()).toHaveText('+48.00',{timeout:10000});
   await close();await page.reload();await trade.getByRole('tab',{name:'订单',exact:true}).click();await heat.click();
   await expect(dialog().locator('.order-pnl-grid')).toHaveAttribute('data-layout','area');
   {const initialSizes=await dialog().locator('.order-pnl-tile').evaluateAll(els=>Object.fromEntries(els.map(el=>[el.dataset.symbol,el.getBoundingClientRect().height])));
   assert(initialSizes.EURUSD>=initialSizes.XAUUSD && initialSizes.XAUUSD>=initialSizes.USDCHF,'approximate area preserves P&L rank with odd symbol count');}
   await dialog().getByRole('button',{name:'筛选 EURUSD 的持仓和挂单',exact:true}).click();
   await expect(dialog()).toHaveCount(0);
   await trade.getByRole('button',{name:/选择交易账户/}).click();await dialog().getByRole('radio',{name:/实盘/}).click();
   await trade.getByRole('tab',{name:'订单',exact:true}).click();await expect(trade.locator('.order-symbol-filter')).toHaveCount(0);
   await expect(heat).toHaveCount(0);
   await expect(trade.locator('.trading-order-row')).toHaveCount(0);
   await trade.getByRole('button',{name:/选择交易账户/}).click();await dialog().getByRole('radio',{name:/模拟/}).click();
   await trade.getByRole('tab',{name:'订单',exact:true}).click();
   await expect(dialog()).toHaveCount(0);
   account.snapshot.orders.push({...base,ticket:'long',symbol:'VERY-LONG-SYMBOL.suffix',profit:'123456789.01'});
   await expect(trade.locator('.trading-order-row')).toHaveCount(8,{timeout:16000});
   for(const theme of ['light','dark'])for(const width of [320,375,412])for(const font of [14,21]){
    await closeIfOpen();
    if(await page.locator('.mobile-app').getAttribute('data-theme')!==theme){await nav.getByRole('link',{name:'更多',exact:true}).click();await page.getByRole('switch',{name:/深色模式/}).click();await open();await trade.getByRole('tab',{name:'订单',exact:true}).click();}
    await page.setViewportSize({width,height:812});await page.evaluate(f=>document.documentElement.style.fontSize=f+'px',font);
    await heat.click();
    for(const layout of ['grid','area']){
     if(await dialog().locator('.order-pnl-grid').getAttribute('data-layout')!==layout)await dialog().getByRole('button',{name:/切换为/}).click();
     await shot(`pnl-${theme}-${width}-${font}-${layout}`);
     assert(await total().evaluate(el=>el.clientHeight<=parseFloat(getComputedStyle(el).lineHeight)+1),"P&L total fits on one line");
     const sizes=await dialog().locator('.order-pnl-tile').evaluateAll(els=>els.map(el=>({h:el.clientHeight,w:el.clientWidth,scroll:el.scrollWidth,inner:el.clientWidth})));
     assert(sizes.every(s=>s.h>=100&&s.scroll<=s.inner+1),'minimum readable tile and no inner overflow');
    }
   }
   await closeIfOpen();await page.evaluate(()=>document.documentElement.style.fontSize='14px');
   // The final page contributes to totals and selection; mismatched snapshots cannot be summed.
   pnlPaged=true;pnlMismatch=true;account.observed_at=2;account.snapshot.captured_at=Date.now();
   account.snapshot.orders=Array.from({length:201},(_,i)=>({...base,ticket:'page-'+i,symbol:i===200?'GBPUSD':'EURUSD',profit:i===200?'2':'1'}));
   await page.reload();await trade.getByRole('tab',{name:'订单',exact:true}).click();await heat.click();
   await expect(dialog().getByRole('status').filter({hasText:'账户正在更新'})).toBeVisible();await expect(total()).not.toHaveText('+202.00');
   await expect(trade.locator('.trading-order-row')).toHaveCount(200);
   pnlMismatch=false;await dialog().getByRole('button',{name:'重试',exact:true}).click();await expect(total()).toHaveText('+202.00');
   await expect(trade.locator('.trading-order-row')).toHaveCount(201);
   await expect(trade.getByRole('button',{name:'更多订单'})).toHaveCount(0);
   await dialog().getByRole('button',{name:'筛选 GBPUSD 的持仓和挂单',exact:true}).click();await expect(dialog()).toHaveCount(0);
   await expect(trade.locator('.trading-order-row')).toHaveCount(1);await expect(trade.locator('.trading-order-row')).toContainText('GBPUSD');
   assert.deepEqual(errors,[]);assert.equal(requests.filter(r=>r.method!=='GET').length,0);
   console.log('P&L acceptance passed: decimal net totals, mixed same-symbol P&L, unknown/zero, A/B persistence, positions+pending filter, clear, account isolation, live updates, pagination generation consistency, 320/375/412 light/dark 100/150%');return;
   async function closeIfOpen(){if(await dialog().count())await close();}
  }
  if(process.env.MOBILE_ARCHIVE_PNL_ONLY){
   archivePnlFixture=true;archivedVisible=true;
   const today=new Date().toISOString().slice(0,10),start=new Date(Date.now()-10*86400000).toISOString().slice(0,10);
   archiveRows=[
    {id:'b'.repeat(64),account_id:account.id,ticket:'recent-win',kind:'closed',side:'buy',symbol:'EURUSD',lots:'0.02',opened:`${start} 10:00:00`,ended:`${start} 11:00:00`,profit:'120',net:'115',commission:'-3',swap:'-2',sources:['bridge']},
    {id:'c'.repeat(64),account_id:account.id,ticket:'recent-loss',kind:'closed',side:'sell',symbol:'GBPUSD',lots:'0.01',opened:`${start} 12:00:00`,ended:`${start} 13:00:00`,profit:'-40',net:'-42',sources:['bridge']},
    {id:'d'.repeat(64),account_id:account.id,ticket:'old',kind:'closed',side:'buy',symbol:'EURUSD',lots:'0.01',opened:'2025-01-01 10:00:00',ended:'2025-01-02 10:00:00',profit:'500',net:'500',sources:['bridge']},
    {id:'e'.repeat(64),account_id:account.id,ticket:'recent-unknown',kind:'closed',side:'buy',symbol:'EURUSD',lots:'0.01',opened:`${start} 14:00:00`,ended:`${start} 15:00:00`,profit:null,net:null,sources:['bridge']},
    {id:'f'.repeat(64),account_id:account.id,ticket:'pending',kind:'ended_pending',side:'buy',symbol:'USDCHF',lots:'0.01',opened:`${start} 16:00:00`,ended:`${start} 17:00:00`,sources:['bridge']},
    {id:'g'.repeat(64),account_id:account.id,ticket:'cash',kind:'cash',symbol:'',amount:'50',ended:`${start} 18:00:00`,sources:['bridge']},
   ];
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('tab',{name:'历史',exact:true}).click();
   if(process.env.MOBILE_HISTORY_LAYOUT){
    await expect(trade.getByRole("button",{name:"按订单"})).toHaveAttribute("aria-pressed","true");
    await trade.locator(".archive-filter-summary").click();
    await dialog().getByRole("button",{name:"近30天"}).click();
    await expect(dialog().getByRole("button",{name:"应用"})).toContainText("3 笔");
    await dialog().getByRole("button",{name:"应用"}).click();
    await expect(trade.locator(".archive-list-row")).toHaveCount(3);
    await screens("history-orders");
    await context.setOffline(true);
    await page.evaluate(()=>dispatchEvent(new Event('offline')));
    await expect(trade.locator('.trading-history-view')).toHaveAttribute('data-offline','true');
    await trade.getByRole("button",{name:"按计划"}).click();
    await expect(trade.getByText('离线时暂无计划历史，联网后自动加载。')).toBeVisible();
    await trade.getByRole("button",{name:"按订单"}).click();
    await expect(trade.getByText('离线时暂无订单历史，联网后自动加载。')).toBeVisible();
    await context.setOffline(false);
    await page.evaluate(()=>dispatchEvent(new Event('online')));
    await expect(trade.locator(".archive-list-row")).toHaveCount(3);
    await trade.getByRole("button",{name:"按计划"}).click();
    await expect(trade.locator(".plan-history-card").first()).toBeVisible();
    await screens("history-plans");
    await trade.locator(".archive-filter-summary").click();
    await expect(dialog().getByRole("button",{name:"应用"})).toContainText("3 笔");
    await screens("history-choices");
    for(const [label,days] of [["近7天",7],["近90天",90],["今年",0]]){
     await dialog().getByRole("button",{name:label,exact:true}).click();
     await dialog().getByRole("button",{name:"应用",exact:true}).click();
     await expect(dialog()).toHaveCount(0);
     await expect.poll(()=>{
      const q=requests.filter(r=>r.path==="/api/trading/history/plans" && !r.query.limit).at(-1)?.query;
      return days ? (Date.parse(q.end)-Date.parse(q.start))/86400000 : q.start.slice(5);
     }).toBe(days||"01-01");
     await trade.locator(".archive-filter-summary").click();
    }
    await close();
    assert.deepEqual(errors,[]);
    console.log("History layout and ranges passed");
    return;
   }
   await trade.getByRole('button',{name:'查看历史盈亏分布',exact:true}).click();
   await expect(dialog().locator('.archive-pnl-scope')).toContainText('全部时间');
   await expect(dialog().locator('.order-pnl-total > strong')).toHaveText('+573.00');
   await expect(dialog().locator('.order-pnl-heading')).toContainText('4 笔已平仓');
   await expect(dialog()).toContainText('1 笔盈亏或费用不完整');
   await expect(dialog().locator('[data-symbol="EURUSD"]')).toContainText('3 笔');
   await close();
   await filterHistory('已平仓');
   await trade.getByRole('button',{name:'筛选历史记录',exact:true}).click();
   await dialog().getByRole('button',{name:'近30天',exact:true}).click();
   await dialog().getByRole('button',{name:'应用',exact:true}).click();
   await expect(dialog()).toHaveCount(0);
   const summaryRequest=()=>requests.filter(request=>request.path==='/api/trading/archive/pnl').at(-1);
   await trade.getByRole('button',{name:'查看历史盈亏分布',exact:true}).click();
   await expect(dialog().locator('.archive-pnl-scope')).toContainText('近30天');
   const before=summaryRequest();assert(before.query.start&&before.query.end,'30-day range sent to summary endpoint');
   await expect(dialog().locator('.order-pnl-heading')).toContainText('2 个品种');
   await dialog().getByRole('button',{name:'筛选 EURUSD 历史订单',exact:true}).click();
   await expect(dialog()).toHaveCount(0);
   await expect(trade.locator('.archive-symbol-chip')).toContainText('EURUSD');
   await expect.poll(()=>requests.some(request=>request.path==='/api/trading/archive/orders'&&request.query.symbol==='EURUSD'&&request.query.start===before.query.start&&request.query.end===before.query.end)).toBe(true);
   await expect(trade.locator('.archive-list-row')).toHaveCount(2);
   await expect(trade.locator('.archive-list-row')).toContainText(['EURUSD','EURUSD']);
   await trade.getByRole('button',{name:'清除 EURUSD 品种筛选'}).click();
   await trade.getByRole('button',{name:'筛选历史记录',exact:true}).click();
   await dialog().getByRole("button",{name:"更多日期"}).click();
   await dialog().getByRole('button',{name:'自定义日期',exact:true}).click();
   await dialog().getByLabel('开始日期').fill('2026-01-01');await dialog().getByLabel('结束日期').fill('2026-01-31');
   await dialog().getByRole('button',{name:'应用',exact:true}).click();
   await trade.getByRole('button',{name:'查看历史盈亏分布',exact:true}).click();
   const custom=summaryRequest();assert.equal(custom.query.start,'2026-01-01');assert.equal(custom.query.end,'2026-02-01');
   await close();
   await trade.getByRole('button',{name:'筛选历史记录',exact:true}).click();
   await dialog().getByRole('button',{name:'资金流水',exact:true}).click();
   await dialog().getByRole('button',{name:'应用',exact:true}).click();
   await trade.getByRole('button',{name:'查看历史盈亏分布',exact:true}).click();
   await expect(dialog()).toContainText('资金流水没有交易盈亏');await expect(dialog().getByRole('button',{name:'查看已平仓盈亏'})).toBeVisible();await close();
   await trade.getByRole('button',{name:'筛选历史记录',exact:true}).click();
   await dialog().getByRole('button',{name:'历史挂单',exact:true}).click();
   await dialog().getByRole('button',{name:'应用',exact:true}).click();
   await trade.getByRole('button',{name:'查看历史盈亏分布',exact:true}).click();
   await expect(dialog()).toContainText('历史挂单没有已实现盈亏');await close();
   await trade.getByRole('button',{name:'筛选历史记录',exact:true}).click();
   await dialog().getByRole('button',{name:'已平仓',exact:true}).click();
   await dialog().getByRole('button',{name:'全部时间',exact:true}).click();
   await dialog().getByRole('button',{name:'应用',exact:true}).click();
   await trade.getByRole('button',{name:'查看历史盈亏分布',exact:true}).click();
   for(const theme of ['light','dark'])for(const width of [320,375,412])for(const font of [14,21])for(const layout of ['grid','area']){
    await page.evaluate(t=>{document.querySelector('.mobile-app').dataset.theme=t},theme);
    await page.setViewportSize({width,height:812});await page.evaluate(f=>document.documentElement.style.fontSize=f+'px',font);
    if(await dialog().locator('.order-pnl-grid').getAttribute('data-layout')!==layout)await dialog().getByRole('button',{name:/切换为/}).click();
    await expect(dialog().locator('.order-pnl-grid')).toHaveAttribute('data-layout',layout);
    await shot(`archive-pnl-${theme}-${width}-${font}-${layout}`);
    assert(await dialog().locator('h2').first().evaluate(el=>el.clientHeight<=parseFloat(getComputedStyle(el).lineHeight)+1),'history title fits on one line');
    const sizes=await dialog().locator('.order-pnl-tile').evaluateAll(els=>els.map(el=>({height:el.clientHeight,width:el.clientWidth,scroll:el.scrollWidth})));
    assert(sizes.every(size=>size.height>=100&&size.scroll<=size.width+1),'archive heatmap tiles remain readable without overflow');
   }
   assert.equal(await page.evaluate(()=>localStorage.getItem('mw-archive-pnl-layout')),'area','layout preference persists');
   await close();await page.evaluate(()=>document.documentElement.style.fontSize='14px');
   await trade.getByRole('button',{name:/选择交易账户/}).click();await dialog().getByRole('button',{name:/展开单独账户/}).click();await dialog().getByRole('radio',{name:/2012 年起，已归档/}).click();
   await trade.getByRole('tab',{name:'历史',exact:true}).click();await trade.getByRole('button',{name:'查看历史盈亏分布',exact:true}).click();
   await expect(dialog().locator('.order-pnl-total > strong')).toHaveText('+4.00');
   await expect(dialog().locator('.order-pnl-tile')).toContainText('含原表 PL');
   assert.deepEqual(errors,[]);assert.equal(requests.filter(r=>r.method!=='GET').length,0);
   console.log(`Archive P&L acceptance passed: filtered full-history API scope, unknown values, 30-day/custom range retention after symbol selection, cash/pending explanation, archived account, 320/375/412 light/dark 100/150%; no writes (${today})`);return;
  }
  if(process.env.MOBILE_ARCHIVE_ALL_ONLY){
   dual=true;archivedVisible=true;archivePnlFixture=true;account.enabled=true;
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   const choose=trade.getByRole('button',{name:/选择交易账户/});
   await choose.click();
   const radios=dialog().getByRole('radio');
   await expect(dialog()).toHaveAccessibleName('选择交易账户');
   await expect(dialog().getByText(/当前账户 ·/)).toHaveCount(0);
   await expect(radios).toHaveCount(3);
   assert.match(await radios.nth(0).getAttribute('aria-label'),/实盘/);
   assert.match(await radios.nth(1).getAttribute('aria-label'),/模拟/);
   assert.match(await radios.nth(2).getAttribute('aria-label'),/全部归档账户/);
   const group=dialog().locator('.trading-entry-group');
   await expect(group).toHaveCSS('border-top-left-radius','16px');
   await expect(group.getByRole('switch')).toHaveCount(2);
   const expand=group.getByRole('button',{name:/展开单独账户 · 2/});
   await expect(radios.nth(2)).toContainText('2 个账户');
   await expect(expand).toHaveAttribute('aria-expanded','false');
   await shot('all-archive-account-drawer');
   await expand.click();
   await expect(radios).toHaveCount(5);
   const years=group.locator('[data-archive-child] [data-kind="year"]');
   await expect(years).toHaveText(['2020','2012']);
   const archiveRows=group.locator('[data-archive-child]');
   for (const row of await archiveRows.all()) {
    await expect(row.locator('.trading-account-details [data-slot="badge"]')).toHaveCount(4);
    assert.deepEqual(await row.locator('.trading-account-details [data-slot="badge"]').evaluateAll(badges => badges.map(badge => badge.dataset.kind)),
     ['mode', 'currency', 'year', 'archive']);
   }
   await screens('archive-account-drawer-expanded');
   await group.getByRole('button',{name:/收起单独账户 · 2/}).click();
   await expect(radios).toHaveCount(3);
   await group.getByRole('switch',{name:/实盘/}).click();
   await expect(dialog().getByRole('heading',{name:'启用账户交易'})).toBeVisible();
   await dialog().getByRole('button',{name:'取消',exact:true}).click();
   await expect(radios).toHaveCount(3);
   await dialog().getByRole('radio',{name:/全部归档账户/}).click();
   await expect(choose.locator('.trading-account-broker')).toHaveText('全部归档账户');
   await expect(choose.locator('.trading-account-login')).toHaveText('2 个账户');
   await expect(choose.locator('.trading-connection-lamp, .trading-channel')).toHaveCount(0);
   await expect(trade.getByText('2 个历史账户 · USD')).toBeVisible();
   await expect.poll(()=>requests.some(request=>request.path==='/api/trading/equity/history'&&request.query.account_ids?.length===2)).toBe(true);
   await expect.poll(()=>requests.some(request=>request.path==='/api/trading/equity/monthly'&&request.query.account_ids?.length===2)).toBe(true);
   await trade.getByRole('tab',{name:'历史',exact:true}).click();
   await expect(trade.locator('.archive-list-row')).toHaveCount(2);
   await expect(trade.locator('.archive-order-account')).toContainText(['NORD','OANDA']);
   await expect.poll(()=>requests.some(request=>request.path==='/api/trading/archive/orders'&&request.query.account_ids?.length===2)).toBe(true);
   await trade.getByRole('button',{name:'筛选历史记录',exact:true}).click();
   await expect.poll(()=>requests.some(request=>request.path==='/api/trading/archive/symbols'&&request.query.account_ids?.length===2)).toBe(true);
   await expect(dialog().getByRole('combobox',{name:'交易品种'})).toBeEnabled();
   await close();
   await trade.getByRole('button',{name:'查看历史盈亏分布',exact:true}).click();
   await expect.poll(()=>requests.some(request=>request.path==='/api/trading/archive/pnl'&&request.query.account_ids?.length===2)).toBe(true);
   await expect(dialog().locator('.archive-pnl-scope')).toBeVisible();
   await shot('all-archive-history');
   assert.deepEqual(errors,[]);
   assert.equal(requests.filter(request=>request.method!=='GET').length,0);
   console.log('Combined archived account UI passed: live/demo/group ordering, individual accounts expandable, aggregate curve/monthly/history/symbol scope, source identity retained');
   return;
  }
  if(process.env.MOBILE_ARCHIVE_CHART_ONLY){
   archivedVisible=true;validArchiveChart=true;
   await page.goto('http://127.0.0.1:'+server.address().port+'/m/trading');
   await trade.getByRole('button',{name:/选择交易账户/}).click();
   await dialog().getByRole('button',{name:/展开单独账户/}).click();
   await dialog().getByRole('radio',{name:/2012 年起，已归档/}).click();
   await trade.getByRole('tab',{name:'历史',exact:true}).click();
   await trade.locator('.archive-list-row').first().click();
   await dialog().getByRole('button',{name:'查看成交图表'}).click();
   await expect(page.getByRole('button',{name:'重新定位成交'})).toHaveAttribute('aria-pressed','true',{timeout:30000});
   const facts=()=>page.evaluate(()=>{const c=MW_TEST_WIDGET.activeChart();return {range:c.getVisibleRange(),shapes:c.getAllShapes().map(s=>({name:s.name,points:c.getShapeById(s.id).getPoints()}))}});
   const visible=async()=>{await settle();const c=await facts();console.log('trade chart',JSON.stringify(c));assert(c.shapes.filter(s=>s.name==='vertical_line').flatMap(s=>s.points).every(p=>p.time>=c.range.from&&p.time<=c.range.to),'both trade ends in view');};
   await visible();await page.screenshot({path:path.join(out,'trade-chart-initial.png')});

   await page.evaluate(()=>MW_TEST_WIDGET.activeChart().setResolution('1'));
   await page.getByRole('button',{name:'重新定位成交'}).click();
   await expect(page.getByRole('button',{name:'重新定位成交'})).toHaveAttribute('aria-pressed','true',{timeout:30000});
   await visible();await page.screenshot({path:path.join(out,'trade-chart-m1.png')});
   await page.getByRole('button',{name:'返回历史订单'}).click();
   await expect(dialog()).toHaveAccessibleName('历史订单详情');
   await close();
   await expect(trade.getByRole('tab',{name:'历史',exact:true})).toHaveAttribute('aria-selected','true');
   assert.deepEqual(errors,[]);console.log('focused archive chart passed');return;
  }
  await page.goto('http://127.0.0.1:' + server.address().port + '/m/more');
  await expect(page.getByRole('heading', { name: '更多' })).toBeVisible();
  const more = page.getByRole('region',{name:'更多设置'});
  const healthRead = page.waitForRequest(req=>new URL(req.url()).pathname==='/api/health'); healthRead.catch(()=>{});
  await pull(more);
  await healthRead;
  assert.deepEqual(await nav.getByRole('link').allTextContents(), ['自选','图表','交易','告警','更多']);
  assert.deepEqual(await nav.getByRole('link').evaluateAll(links=>links.map(link=>new URL(link.href).pathname)),['/m','/m/chart','/m/trading','/m/alerts','/m/more'],'trading is centered in the five-item primary navigation');
  await page.getByRole('link', { name: /^数据管理/ }).click();
  await expect(page).toHaveURL(/\/m\/data$/);
  await expect(nav.getByRole('link', { name: '更多' })).toHaveAttribute('aria-current', 'location');
  await page.getByRole('button', { name: '返回更多' }).click();
  await expect(page).toHaveURL(/\/m\/more$/);
  await open();
  const trend = trade.getByRole('region', {name:'权益趋势'});
  const picker = trend.getByRole('button', {name:/查看每日权益/});
  const legend = trend.getByRole('button', {name:'权益趋势图例说明'});
  await expect(legend).toHaveAttribute('aria-expanded','false');
  await legend.tap();
  await expect(dialog()).toHaveAccessibleName('权益趋势图例');
  await expect(dialog().getByText('真实权益',{exact:true})).toBeVisible();
  await expect(dialog().getByText('账户权益',{exact:true})).toBeVisible();
  await page.evaluate(() => dispatchEvent(new Event('mw-mobile-back', { cancelable: true })));
  await expect(dialog()).toHaveCount(0);
  const estimateLine = trend.locator('.equity-line.real.estimated');
  const measuredLine = trend.locator('.equity-line.real.observed');
  await expect(estimateLine).toHaveAttribute('d', /^M[^M]+L/);
  await expect(measuredLine).toHaveAttribute('d', /^M[^M]+L/);
  await expect(estimateLine).toHaveCSS('stroke-dasharray', '7px, 2px');
  // Hiding the plotted lines must change actual pixels, both at rest and after tap release.
  const assertPainted = async () => {
   const surface = trend.locator('.equity-plot-surface');
   const before = await surface.screenshot();
   const lines = surface.locator('.equity-line');
   await lines.evaluateAll(nodes => nodes.forEach(node => node.style.visibility = 'hidden'));
   const withoutLines = await surface.screenshot();
   await lines.evaluateAll(nodes => nodes.forEach(node => node.style.removeProperty('visibility')));
   assert(!before.equals(withoutLines), 'equity curves must be visible without holding the chart');
  };
  await assertPainted();
  await expect(trend.locator('.equity-marker.real')).toBeVisible();
  await picker.tap({position:{x:6,y:45}});
  await expect(trend.getByText(/历史估算 ·/)).toBeVisible();
  await assertPainted();
  await picker.press('ArrowRight');
  await expect(trend.getByText(/券商实测 ·/)).toBeVisible();
  await picker.press('Escape');
  await expect(trend.getByRole('button', {name:'6月',exact:true})).toHaveAttribute('aria-pressed','true');
  await expect(trend.getByText(/均线|按 UTC 日期|虚线为历史估算/)).toHaveCount(0);
  const quarter = page.waitForRequest(r=>new URL(r.url()).searchParams.get('period') === '3m');
  await trend.getByRole('button', {name:'3月',exact:true}).click();
  await quarter;
  await trend.getByRole('button', {name:'年度',exact:true}).click();
  await expect(trend.getByRole('button',{name:'选择年度，当前为 2026 年'})).toBeVisible();
  await trend.getByRole('button',{name:'选择年度，当前为 2026 年'}).tap();
  await expect(dialog()).toHaveAccessibleName('选择年度');
  await expect(dialog().getByRole('group', {name:'权益数据年度'}).getByRole('button')).toHaveText(['2026 年今年', '2025 年']);
  await expect(dialog().getByRole('button', {name:/2026 年/})).toHaveAttribute('aria-pressed','true');
  await dialog().getByRole('button',{name:/2025 年/}).tap();
  await expect(dialog()).toHaveCount(0);
  await expect(trend.getByRole('button',{name:'选择年度，当前为 2025 年'})).toBeVisible();
  await trend.getByRole('button',{name:'3月',exact:true}).click();
  await trend.getByRole('button',{name:'年度',exact:true}).click();
  await expect(trend.getByRole('button',{name:'选择年度，当前为 2025 年'})).toBeVisible();
  await expect(trend.locator('.equity-line.broker.estimated')).toHaveAttribute('d', /^M[^M]+L[^M]+L/);
  await expect(estimateLine).toHaveAttribute('d', /^M[^M]+M[^M]+$/);
  await expect(measuredLine).toHaveAttribute('d', '');
  const size = await picker.boundingBox();
  await picker.tap({position:{x:size.width / 2,y:45}});
  await expect(trend.getByText('缺少止损', {exact:true})).toBeVisible();
  await trend.getByRole('button', {name:'30天',exact:true}).click();
  await nav.getByRole('link', { name: '更多' }).click();
  for (const theme of ['light', 'dark']) for (const width of [320, 375, 412]) for (const font of [14, 21]) {
   if (await page.locator('.mobile-app').getAttribute('data-theme') !== theme) await page.getByRole('switch', { name: /深色模式/ }).click();
   await page.setViewportSize({ width, height: 812 }); await page.evaluate(f => document.documentElement.style.fontSize = f + 'px', font);
   await open(); await expect(trade.getByRole('button', { name: /选择交易账户，当前为模拟/ })).toBeVisible();
   await expect(trade.locator('.trading-assets dl > div').filter({has:page.locator('dt', {hasText:'余额'})}).locator('dd')).toHaveText('10,000.00');
   const geometry = await trade.evaluate(el => {
    const list=el.querySelector('[role="tablist"]'), root=list.closest('[data-slot="tabs"]');
    const panel=el.querySelector('[role="tabpanel"]'), r=root.getBoundingClientRect(), l=list.getBoundingClientRect(), p=panel.getBoundingClientRect();
    return { root:r.width, list:l.width, panel:p.width, listBottom:l.bottom, panelTop:p.top, listHeight:l.height,
      tabs:[...list.querySelectorAll('[role="tab"]')].map(t=>({width:t.getBoundingClientRect().width,height:t.getBoundingClientRect().height,top:t.getBoundingClientRect().top})) };
   });
   assert(geometry.list >= geometry.root-2 && geometry.panel >= geometry.root-2, 'tabs and panel span the trading width');
   assert(geometry.panelTop >= geometry.listBottom-2 && geometry.listHeight < 100, 'horizontal tabs precede the panel');
   assert(geometry.tabs.every(t=>t.width>=44 && t.height>=44 && Math.abs(t.top-geometry.tabs[0].top)<2), 'four touch tabs share one row');
   await expect(trade.getByRole('table')).toBeHidden();
   await expect(trade.locator('.equity-primary strong')).toHaveText('9,880.00');
   await expect(trade.getByText('−1.20%', {exact:true})).toBeVisible();
   await expect(trade.getByRole('region', {name:'权益趋势'})).toBeVisible();
   const runtime=trade.getByRole('region',{name:'OMS运行摘要'});
   await expect(runtime.getByRole('button',{name:/1 持仓/})).toBeVisible();
   await expect(runtime.getByRole('button',{name:/0 挂单/})).toBeVisible();
   if(theme==='light'&&width===375&&font===14){
    await runtime.getByRole('button',{name:/1 持仓/}).click();
    await expect(trade.getByRole('tab',{name:'订单'})).toHaveAttribute('aria-selected','true');
    await expect(trade.locator('[data-trading-group="position"]')).toBeVisible();
    await trade.getByRole('tab',{name:'概览'}).click();
    await settle();
    const attentionSpec={...spec,title:'保护核对夹具',attached:{ticket:'12345678'}};
    const attentionFixture={...plan,id:'attention-fixture',state:'active',approved_version:1,spec:attentionSpec,supervision:{status:'interrupted',reason:'trading_management',last_checked_at:Date.now(),last_evaluated_at:null,next_action:'等待值守进程恢复'}};
    account.plans.push(attentionFixture); account.snapshot.protection_conflicts={'12345678':{sl:'1.09000'}}; await pull();
    await expect(trade.getByRole('button',{name:/需要处理 2 项/})).toBeVisible();
    await expect(trade.getByRole('button',{name:/券商保护待核对/})).toBeVisible();
    await trade.getByRole('button',{name:/需要处理 2 项/}).click();
    await expect(trade.getByRole('tab',{name:'计划'})).toHaveAttribute('aria-selected','true');
    await expect(trade.locator('[data-trading-group="attention"]')).toBeVisible();
    account.plans.pop(); delete account.snapshot.protection_conflicts; await pull();
    await trade.getByRole('tab',{name:'概览'}).click(); await settle();
   }
   const surface = await trend.locator('.equity-plot-surface').boundingBox();
   const lastDate = await trend.locator('.equity-dates span').last().boundingBox();
   const priceAxis = await trend.locator('.equity-axis').boundingBox();
   assert(lastDate.y >= surface.y + surface.height - 1 && lastDate.x + lastDate.width <= surface.x + surface.width + 1, 'dates stay below the plot');
   assert(priceAxis.x - lastDate.x - lastDate.width >= 8, 'last date stays clear of price labels');
   await shot(`overview-${theme}-${width}-${font}`);
   await trend.getByRole('button', {name:'年度',exact:true}).tap();
   await shot(`annual-${theme}-${width}-${font}`);
   await trend.getByRole('button', {name:'选择年度，当前为 2026 年'}).tap();
   await expect(dialog()).toHaveAccessibleName('选择年度');
   await shot(`year-picker-${theme}-${width}-${font}`);
   await page.evaluate(() => dispatchEvent(new Event('mw-mobile-back', {cancelable:true})));
   await expect(dialog()).toHaveCount(0);
   await trade.getByRole('tab', { name: '计划', exact:true }).click();
   await trade.getByRole('button', { name: /模拟计划/ }).click();
   await expect(dialog()).toHaveAccessibleName(spec.title);
   await expect(dialog().getByText(/数量待核对，差额 0.01 手/)).toBeVisible();
   await dialog().getByRole('button',{name:/交易思路与版本/}).click();
   await dialog().locator('.version-card > details > summary').first().click();
   await expect(dialog().getByText(/原始仓位的 50%/)).toBeVisible();
   await expect(dialog().getByText('完整快照', {exact: true})).toBeHidden();
   await shot(`plan-${theme}-${width}-${font}`);
   await close();
   await page.evaluate(() => dispatchEvent(new Event('mw-mobile-back', { cancelable: true })));
   await expect(dialog()).toHaveCount(0); await expect(trade.getByRole('tab', { name: '计划' })).toHaveAttribute('aria-selected', 'true');
   await nav.getByRole('link', { name: '更多' }).click();
  }
  await page.setViewportSize({ width: 375, height: 812 }); await page.evaluate(() => document.documentElement.style.fontSize = '14px');
  account.identity.currency = 'CHF';
  account.snapshot.usd_chf_quote = { bid: '0.80', ask: '0.82', observed_at: 0 };
  await open();
  await expect(trade.locator('.equity-primary small')).toHaveText('CHF');
  const channelIcon = trade.locator('.trading-account-trigger .trading-channel');
  await expect(trade.getByText('连接与报价')).toHaveCount(0);
  await expect(channelIcon).toHaveCount(1);
  const header = trade.getByRole('tablist'), primary = trade.locator('.equity-primary strong'), drawdown = trade.locator('.equity-comparison b');
  await expect(trade.getByText('最大回撤',{exact:true})).toBeVisible();
  const beforeRisk = {...account.equity_risk};
  account.equity_risk = {...beforeRisk, real_equity:null, percent:null, reason:'EURUSD 报价过期', band:'unknown', paused:true};
  const bar = await header.boundingBox(), scroll = trade.locator('.trading-panel-scroll'), pane = await scroll.boundingBox();
  const xPull = pane.x+90, yPull = pane.y+18;
  await touch.send('Input.dispatchTouchEvent',{type:'touchStart',touchPoints:[{x:xPull,y:yPull}]});
  for(let i=1;i<=7;i++)await touch.send('Input.dispatchTouchEvent',{type:'touchMove',touchPoints:[{x:xPull,y:yPull+24*i}]});
  const indicator=trade.getByText('松开刷新',{exact:true});
  await expect(indicator).toBeVisible();
  assert(Math.abs((await header.boundingBox()).y-bar.y)<1);
  assert((await indicator.boundingBox()).y>=bar.y+bar.height-1);
  const refreshed=page.waitForResponse(r=>new URL(r.url()).pathname===accountsPath&&r.ok());
  await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});await refreshed;
  await expect(primary).toHaveText('9,880.00');await expect(drawdown).toHaveText('−1.20%');
  await expect(trade.locator('.trading-assets')).not.toContainText(/EURUSD|已暂停开仓/);
  await expect(trade.locator('.equity-pause-notice')).toHaveCount(0);
  await expect(trade.getByText('已暂停新增风险',{exact:true})).toHaveCount(0);
  await expect(trade.getByText(/逐时数据/)).toHaveCount(0);
  const facts=await trade.locator('.equity-facts dd').first().boundingBox();
  await page.touchscreen.tap(facts.x+facts.width/2,facts.y+facts.height/2);
  await expect(dialog().getByText('EURUSD 报价过期')).toBeVisible();
  await expect(dialog().getByRole('button',{name:'手动恢复开仓'})).toBeDisabled();
  await close();
  account.blockers = ['BROKER_OFFLINE']; await pull();
  await expect(trade.getByText('交易暂不可用',{exact:true})).toHaveCount(0);
  await expect(trade.locator('.trading-notice')).toHaveCount(0);
  await trade.getByRole('tab',{name:'计划',exact:true}).click();
  await expect(trade.getByRole('button',{name:'新建交易计划'})).toBeEnabled();
  await trade.getByRole('tab',{name:'概览',exact:true}).click();
  account.blockers = [];
  // Returning to a fresh Web document can still recover each last valid reading.
  await page.reload();await expect(primary).toHaveText('9,880.00');await expect(drawdown).toHaveText('−1.20%');
  account.equity_risk = {...account.equity_risk,real_equity:'0'};
  await pull();await expect(primary).toHaveText('0.00');await expect(drawdown).toHaveText('−1.20%');
  account.equity_risk = {...account.equity_risk,year:2025};
  await pull();await expect(drawdown).toHaveText('待计算');
  account.equity_risk = {...beforeRisk,percent:'0'};
  await pull();await expect(drawdown).toHaveText('0.00%');await expect(primary).toHaveText('9,880.00');
  account.equity_risk = beforeRisk;
  for (const blocker of ['EA_ONLINE', 'BROKER_ONLINE', 'TRADING_ALLOWED', 'SNAPSHOT_STALE']) {
   account.blockers = [blocker];
   await pull();
   await expect(channelIcon).toHaveCount(1);
   account.blockers = [];
   await pull();
   await expect(channelIcon).toHaveCount(1);
  }
  const cdp = await context.newCDPSession(page);
  const overview = trade.getByRole('tabpanel', { name: '概览', exact: true });
  const bounds = await overview.boundingBox();
  const y = Math.min(bounds.y + 80, 600), x = 310;
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchStart', touchPoints: [{ x, y }] });
  for (let step = 1; step <= 8; step++) {
   await cdp.send('Input.dispatchTouchEvent', { type: 'touchMove', touchPoints: [{ x: x - step * 20, y }] });
   await page.waitForTimeout(16);
  }
  const dragged = await overview.boundingBox();
  assert(dragged.x < bounds.x - 40, 'panel follows touch before release');
  await page.screenshot({ path: path.join(out, 'swipe-before-release.png') });
  await cdp.send('Input.dispatchTouchEvent', { type: 'touchEnd', touchPoints: [] });
  await expect(trade.getByRole('tab', { name: '计划', exact: true })).toHaveAttribute('aria-selected', 'true');
  await cdp.detach();
  await trade.getByRole('tab', { name: '订单', exact: true }).click();
  await expect(trade.getByText('账户币种')).toHaveCount(0);
  const createPlan = trade.getByRole('button', {name:'新建交易计划',exact:true});
  await expect(trade.getByRole('button',{name:'市价开仓'})).toHaveClass(/mobile-header-icon/);
  await expect(trade.getByRole('button', {name:'查看历史订单'})).toHaveCount(0);
  const positionRow = trade.locator('.trading-order-row').filter({hasText:'EURUSD'}).first();
  const position = positionRow;
  const linkedSpec={...spec,title:'关联持仓计划',attached:{ticket:'12345678'}};
  const linkedPlan={...plan,id:'linked-plan-fixture',state:'active',approved_version:1,approved_spec:linkedSpec,spec:linkedSpec,
   supervision:{status:'watching',reason:null,last_checked_at:Date.now(),last_evaluated_at:Date.now(),input_at:Date.now(),command_id:null,next_action:'收紧至保本'},
   watch:{status:'managing',filled:true,next:'收紧至保本',protection_status:'done',current_sl:'1.09500'},
   broker_review:{...review,quantity_difference:{},orders:[account.snapshot.orders[0]],next_steps:[]},commands:[]};
  account.plans.push(linkedPlan); await pull();
  await expect(positionRow).toContainText('关联持仓计划');
  const pending = trade.getByRole('button', {name:/EURUSD.*buy 0\.05/});
  await expect(position).toHaveCSS('background-color','rgba(0, 0, 0, 0)');
  await expect(position).toHaveCSS('border-top-width','0px');
  for (const width of [320,375,412]) for (const theme of ['light','dark']) for (const font of [14,21]) {
    await page.setViewportSize({width,height:812});
    await page.evaluate(({theme,font})=>{
      document.querySelector('.mobile-app').dataset.theme=theme;
      document.documentElement.style.fontSize=font+'px';
    },{theme,font});
    await settle();
    const row = await positionRow.evaluate(el=>{
      const summary=el;
      const first=summary.querySelector('.order-line').getBoundingClientRect();
      const second=summary.querySelector('.order-prices').getBoundingClientRect();
      const profit=summary.querySelector('b').getBoundingClientRect();
      const bounds=summary.getBoundingClientRect();
      const clip=el.closest('[data-slot="carousel-content"]').getBoundingClientRect();
      return {visible:bounds.bottom<=clip.bottom+1,fits:el.scrollWidth<=el.clientWidth+1,separate:second.top>=first.bottom,
        right:Math.abs(profit.right-first.right)<1,touch:bounds.height>=54};
    });
    assert.deepEqual(row,{visible:true,fits:true,separate:true,right:true,touch:true});
    await shot(`orders-${theme}-${width}-${font}`);
  }
  await page.setViewportSize({width:375,height:812});
  await page.evaluate(()=>document.documentElement.style.fontSize='14px');
  await shot('orders');
  await expect(position).toHaveAccessibleName(/buy 0[.]20.*入场价 1[.]10010.*当前价 1[.]09990/);
  await expect(position).not.toContainText(/止损|止盈/);
  await expect(position.locator('button,svg')).toHaveCount(0);
  await position.locator('.order-prices').tap();
  await expect(dialog()).toHaveAccessibleName(/· .* 手$/);
  await dialog().getByRole('button',{name:'关联持仓计划'}).click();
  await dialog().getByRole('region',{name:'关联券商订单'}).getByRole('button',{name:/#12345678/}).click();
  await expect(dialog()).toHaveAccessibleName(/· .* 手$/);
  await close();
  await expect(planPage).toBeVisible();
  await close();
  await expect(trade.getByRole('tab',{name:'订单',exact:true})).toHaveAttribute('aria-selected','true');
  await position.locator('.order-prices').tap();
  await expect(dialog().getByText('#12345678',{exact:true})).toBeVisible();
  await expect(dialog().getByText(/买入 0[.]20 手/)).toBeVisible();
  await expect(dialog().getByText('1.09000 / 1.12000')).toBeVisible();
  await expect(dialog()).toContainText('OMS 下一步 · 收紧至保本');
  await expect(dialog()).toContainText('计划保护 · 计划保护已确认');
  await dialog().getByRole('button', { name: '平仓', exact: true }).click();
  await expect(dialog().getByLabel('手数')).toHaveValue('0.20');
  await expect(dialog().getByText(/部分平仓/)).toBeVisible();
  await close();
  const partialSpec={...spec,schema_version:2,title:'EURUSD 分笔退出',steps:[
   {...spec.steps[0],module:'entry'},
   {...spec.steps[1],module:'exit',trigger:'entry',targets:['entry'],condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'3'},
    intent:{...spec.steps[1].intent,close_remaining:true,original_fraction:undefined}}]};
  const partialPlan={...plan,id:'partial-exit-fixture',state:'stopped',approved_version:1,version:1,
   spec:partialSpec,approved_spec:partialSpec,
   broker_review:{...review,quantity_difference:{},protection_conflicts:{},unresolved_commands:[],next_steps:[],orders:[account.snapshot.orders[0]]},
   watch:{status:'needs_review',reason:'GROUP_EXIT_INCOMPLETE'},
   conditions:[{step_id:'flat',version:1,evidence:{exit_triggered:true,targets:[
    {ticket:'12345678',lots:'0.20',close_lots:'0.10',state:'succeeded',confirmed:true,command_id:'cmd-confirmed'},
    {ticket:'12345679',lots:'0.05',close_lots:'0.05',state:'rejected',command_id:'cmd-rejected'},
    {ticket:'12345680',lots:'0.10',close_lots:'0.10'}]}}]};
  account.plans.push(partialPlan); await pull();
  await trade.getByRole('tab',{name:'计划',exact:true}).click();
  await trade.getByRole('button',{name:/分笔退出/}).first().click();
  await expect(dialog()).toContainText('分笔退出中断 · 请重新审阅余仓');
  await expect(dialog()).toContainText('已确认');
  await expect(dialog()).toContainText('已拒绝');
  await expect(dialog()).toContainText('未发送');
  await screens('partial');
  await close();
  account.plans.pop();
  await trade.getByRole('tab',{name:'订单',exact:true}).click();
  const sellOrder = {...account.snapshot.orders[0], ticket:'sell-fixture', symbol:'SILVER', order_type:'sell', lots:'0.20300000'};
  account.snapshot.instruments.push({symbol:'SILVER',lot_step:'0.001',tick_size:'0.001'});
  account.snapshot.orders.push(sellOrder);
  await settle(); await refreshAccountRead();
  const sellRow = trade.getByRole('button',{name:/SILVER.*sell 0[.]203/});
  await expect(sellRow).toHaveAccessibleName(/当前价 —/);
  sellOrder.valuation = {bid:'1.091',ask:'1.098',tick_size:'0.001',observed_at:Date.now()};
  await settle(); await refreshAccountRead();
  await expect(sellRow).toHaveAccessibleName(/当前价 1[.]0980/);
  account.snapshot.quotes.SILVER = {bid:'1.090',ask:'1.092',observed_at:sellOrder.valuation.observed_at+1000};
  await settle(); await refreshAccountRead();
  await expect(sellRow).toHaveAccessibleName(/当前价 1[.]0920/);
  account.snapshot.orders.pop();
  account.snapshot.instruments.pop();
  delete account.snapshot.quotes.SILVER;
  account.snapshot.orders.push({...account.snapshot.orders[0], ticket:'99999999', status:'pending', order_type:'buy_limit', lots:'0.05'});
  await settle(); await refreshAccountRead();
  await pending.tap();
   await screens('pending');
  await dialog().getByRole('button', { name:'撤单', exact:true }).click();
  await expect(dialog().getByRole('heading', { name:'风险限制' })).toBeVisible();
  await expect(dialog().getByText(/#99999999/)).toBeVisible();
  await shot('order-cancel'); await screens('order-cancel');
  await close();
  account.snapshot.orders.pop();
  await settle(); await refreshAccountRead();
  await expect(pending).toHaveCount(0);
  await position.tap();
  await dialog().getByRole('button', { name: '修改', exact: true }).click();
  await shot('order-modify'); await screens('order-modify');
  await dialog().getByRole('button', { name: /下一步/ }).click();
  await expect(dialog().getByRole('alert')).toContainText('至少一项修改');
  await close();
  await trade.getByRole('tab',{name:'计划',exact:true}).click();
  await createPlan.click();
  await dialog().getByRole('button',{name:/^新建计划/}).click();
  const editor = page.locator('.plan-entry-page');
  await expect(editor).toHaveAccessibleName('新建计划');
  await editor.getByRole('button',{name:'做多',exact:true}).click();
  await editor.locator('[data-module="entry"] .plan-editor-trigger').click();
  await editor.getByText('执行限制',{exact:true}).click();
  await expect(editor.getByLabel('最大提交点差')).toBeVisible();
  await expect(editor.getByLabel('最大成交偏离')).toHaveCount(0);
  await shot('order-entry');
  await editor.getByRole('combobox',{name:'手数方式'}).click();
  await page.getByRole('option',{name:'固定手数'}).click();
  await editor.getByLabel('手数', { exact: true }).fill('0.10');
  await page.evaluate(() => dispatchEvent(new Event('mw-mobile-back', { cancelable: true })));
  await expect(page.getByRole('alertdialog')).toBeVisible();
  await page.getByRole('alertdialog').getByRole('button', { name: /继续编辑|取消/ }).click();
  await expect(editor.getByLabel('手数', { exact: true })).toHaveValue('0.10');
  await editor.getByRole('button',{name:'止盈',exact:true}).click();
  for (const [label, value] of [['挂单目标价', '1.09800'], ['初始止损（必填）', '1.09000'], ['止盈（选填）', '1.12000'],
    ['最大提交点差', '0.00030'], ['允许亏损 USD', '200'], ['账户累计风险上限 USD', '400']])
    await editor.getByLabel(label, { exact: true }).fill(value);
  await editor.getByRole('combobox',{name:'挂单方式'}).click();
  await page.getByRole('option',{name:'Buy Limit'}).click();
  await page.setViewportSize({ width: 375, height: 480 });
  await editor.getByRole('button', { name: '审阅计划' }).scrollIntoViewIfNeeded(); await shot('form-short');
  failSave = true; await editor.getByRole('button', { name: '审阅计划' }).click();
  await expect(editor.getByRole('alert')).toContainText('模拟保存超时');
  await editor.getByRole('button', { name: '审阅计划' }).click();
  await expect(editor).toHaveAccessibleName('审阅计划');
  const saves = requests.filter(r => r.path === '/api/trading/plans'); assert.equal(saves.length, 2); assert.deepEqual(saves[0].body, saves[1].body);
  assert.equal(requests.filter(r => ['/api/trading/approve','/api/trading/commands'].includes(r.path)).length, 0);
  await shot('plan-approval'); await screens('plan-approval');
  await editor.getByRole('button', { name: '批准计划', exact:true }).click();
  await expect(editor).toContainText('已批准');
  assert.equal(requests.filter(r => r.path === '/api/trading/control').length, 0);
  await editor.getByRole('button', { name: '启动值守', exact:true }).click();
  await expect(editor.getByRole('status')).toContainText('值守已启动'); await shot('supervision-started');
  await editor.getByRole('button', {name:'返回计划列表'}).click();
  assert.equal(requests.filter(r => r.path === '/api/trading/approve-entry').length, 1);
  assert.equal(requests.filter(r => r.path === '/api/trading/commands').length, 0);
  account.blockers = ['RESULT_UNKNOWN']; await pull();
  await expect(trade.getByText(/存在未知结果|交易暂不可用/)).toHaveCount(0);
  await expect(trade.locator('.trading-notice')).toHaveCount(0);
  await expect(trade.getByRole('button', { name: '新建交易计划' })).toBeEnabled();
  await trade.getByRole('tab',{name:'历史',exact:true}).tap();
  await expect(trade.getByText('暂无对应记录',{exact:true})).toBeVisible();
  await expect(trade.getByText('交易事件', { exact: true })).toHaveCount(0);
  account.snapshot.history = [
   {...account.snapshot.orders[0], ticket:'closed-fixture', status:'closed', profit:'12.345', commission:'-0.200', swap:'-0.005', broker_time:'2026.12.08 10:30:00'},
   {...account.snapshot.orders[0], ticket:'cancel-fixture', status:'cancelled', order_type:'buy_limit', broker_time:'2026.12.08 12:00:00'}
  ];
  archiveRows = [
   {id:'1'.repeat(64),account_id:account.id,ticket:'closed-fixture',kind:'closed',side:'buy',symbol:'EURUSD',lots:'0.12',opened:'2026-12-08 10:00:00',ended:'2026-12-08 10:30:00',open_price:'1.10010',close_price:'1.10090',profit:'12.345',commission:'-0.200',swap:'-0.005',net:'12.14',currency:'USD',sources:['bridge'],chart:{reason:'模拟时间未绑定交易商时区'}} ,
   {id:'d'.repeat(64),account_id:account.id,ticket:'cancel-fixture',kind:'cancelled',side:'buy_limit',symbol:'EURUSD',lots:'0.12',opened:'2026-12-08 12:00:00',open_price:'1.10010',currency:'USD',sources:['bridge']}
  ];
  const historyRefresh=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/trading/archive/orders'&&r.ok());
  await pull();
  await historyRefresh;
  const closedRow = trade.locator('.archive-list-row').filter({hasText:'12.14'});
  await expect(closedRow).toContainText('+12.14');
  await expect(closedRow.locator('b')).toHaveAttribute('data-pnl','gain');
  await closedRow.tap();
  await expect(dialog()).toHaveAccessibleName('历史订单详情');
  await expect(dialog().getByText('EURUSD',{exact:true})).toBeVisible();
  await expect(dialog().locator('.archive-amount')).toContainText('+12.14');
  await screens('closed-detail');
  await expect(dialog().getByText('closed-fixture',{exact:true})).toBeVisible();
  await expect(dialog().locator('.archive-timeline time')).toHaveText(['2026-12-08 10:00:00','2026-12-08 10:30:00']);
  await expect(dialog().getByRole('button',{name:'平仓',exact:true})).toHaveCount(0);
  await close();
  await filterHistory('历史挂单');
  await expect(trade.locator('.archive-list-row').filter({hasText:'已撤销'})).toBeVisible();
  await context.setOffline(true); await page.evaluate(() => dispatchEvent(new Event('offline')));
  await expect(channelIcon).toHaveCount(1);
  await expect(trade.getByText(/当前离线/)).toBeVisible(); await shot('unknown-offline');
  await expect(trade.locator('.archive-list-row').filter({hasText:'已撤销'})).toBeVisible();
  await context.setOffline(false); await page.evaluate(() => dispatchEvent(new Event('online')));
  await expect(trade.getByRole('button',{name:'新建交易计划'})).toHaveCount(0);
  await expect(trade.getByRole('button',{name:'筛选历史记录'})).toHaveAttribute('data-active','true');
  archiveRows.push(...Array.from({length:83},(_,i)=>({...archiveRows[0],id:i.toString(16).padStart(64,'0'),ticket:'page-'+i})));
  failArchivePage=3;
  await filterHistory('已平仓');
  await expect(trade.locator('.archive-list-row')).toHaveCount(50);
  await settle();
  await trade.locator('.archive-load-status').scrollIntoViewIfNeeded();
  await expect(trade.getByRole('button',{name:'加载失败，点此重试'})).toBeVisible();
  await expect(trade.locator('.archive-list-row')).toHaveCount(50);
  await trade.getByRole('button',{name:'加载失败，点此重试'}).click();
  await expect(trade.locator('.archive-list-row')).toHaveCount(84);
  await expect(trade.locator('.archive-day')).toHaveText(['2026年12月8日']);
  await expect(trade.getByText('已显示全部记录',{exact:true})).toBeVisible();
  await expect(trade.getByRole('button',{name:'更早记录'})).toHaveCount(0);
  await trade.getByRole('button',{name:'筛选历史记录'}).click();
  await dialog().getByRole("button",{name:"更多日期"}).click();
   await dialog().getByRole('button',{name:'指定年度',exact:true}).click();
  await dialog().getByLabel('年度',{exact:true}).fill('2026');
  await dialog().getByRole('combobox',{name:'交易品种',exact:true}).click();
  await expect(page.getByRole('option',{name:'全部品种',exact:true})).toBeVisible();
  await expect(page.getByRole('option',{name:'USDCAD',exact:true})).toHaveCount(0);
  await expect(page.getByRole('option',{name:'USDCHF',exact:true})).toHaveCount(0);
  await expect(page.getByRole('option',{name:'GBPUSD',exact:true})).toHaveCount(0);
  await page.getByRole('option',{name:'EURUSD',exact:true}).click();
  const filteredRequest=page.waitForRequest(r=>{const u=new URL(r.url());return u.pathname==='/api/trading/archive/orders'&&u.searchParams.get('start')==='2026-01-01'&&u.searchParams.get('end')==='2027-01-01'&&u.searchParams.get('symbol')==='EURUSD'});
  await dialog().getByRole('button',{name:'应用',exact:true}).click();await filteredRequest;
  await expect(trade.locator('.archive-filter-summary')).toHaveText('已平仓 · 2026年');
  await expect(trade.locator('.archive-symbol-chip')).toHaveText('EURUSD');
  await trade.getByRole('button',{name:'筛选历史记录'}).click();
  await dialog().getByRole('button',{name:'历史挂单',exact:true}).click();
  const symbolSelect=dialog().getByRole('combobox',{name:'交易品种',exact:true});
  await expect(symbolSelect).toBeEnabled(); await expect(symbolSelect).toContainText('全部品种');
  await symbolSelect.click();
  await expect(page.getByRole('option',{name:'EURUSD',exact:true})).toHaveCount(0);
  await page.getByRole('option',{name:'USDCAD',exact:true}).click();
  const scopeRequest=page.waitForRequest(r=>{const u=new URL(r.url());return u.pathname==='/api/trading/archive/symbols'&&u.searchParams.get('start')==='2025-01-01'&&u.searchParams.get('end')==='2026-01-01'&&u.searchParams.get('group')==='pending_history'&&!u.searchParams.has('symbol')});
  await dialog().getByLabel('年度',{exact:true}).fill('2025');await scopeRequest;
  await expect(symbolSelect).toBeEnabled();await expect(symbolSelect).toContainText('全部品种');
  await expect(dialog().getByText('当前类型和时间范围内暂无交易品种。')).toBeVisible();
  await symbolSelect.click();await expect(page.getByRole('option')).toHaveCount(1);
  await page.getByRole('option',{name:'全部品种',exact:true}).click();
  await close(); // Cancel retains the previously applied EURUSD filter.
  await expect(trade.locator('.archive-filter-summary')).toHaveText('已平仓 · 2026年');
  await expect(trade.locator('.archive-symbol-chip')).toHaveText('EURUSD');
  for(const theme of ['light','dark'])for(const width of [375,412])for(const font of [14,21]){
   await page.setViewportSize({width,height:812});await page.locator('.mobile-app').evaluate((el,theme)=>el.dataset.theme=theme,theme);await page.evaluate(font=>document.documentElement.style.fontSize=font+'px',font);
   await trade.getByRole('button',{name:'筛选历史记录'}).click();await shot(`history-filters-${theme}-${width}-${font}`);await close();
  }
  await page.setViewportSize({width:375,height:812});await page.evaluate(()=>document.documentElement.style.fontSize='14px');
  await nav.getByRole('link', { name: '更多' }).click();
  hideLinkedPlan = true; account.blockers = [];
  const writesBefore = requests.filter(r => r.path.startsWith('/api/trading/') && r.method === 'POST').length;
  await page.goto('http://127.0.0.1:' + server.address().port + '/m/more?panel=trading&account=demo-fixture&plan=plan-fixture&command=command-fixture');
  await expect(dialog()).toHaveAccessibleName('执行依据');
  await expect(dialog()).toContainText('未找到关联凭证');
  assert.equal(requests.filter(r => r.path.startsWith('/api/trading/') && r.method === 'POST').length, writesBefore, 'notification plan link is read only');
  await dialog().getByRole('button', { name: '返回', exact: true }).click();
  await expect(page).toHaveURL(/\/m\/trading\/plan\/demo-fixture\/plan-fixture$/);
  await expect(dialog()).toHaveAccessibleName(spec.title);
  await dialog().getByRole('button', { name: '批准当前版本', exact: true }).click();
  await expect(dialog().getByRole('button', { name: '批准当前版本', exact: true })).toHaveCount(0);
  await expect(dialog().getByRole('button', { name: '激活批准计划', exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/m\/trading\/plan\/demo-fixture\/plan-fixture$/);
  await close();
  await nav.getByRole('link', { name: '更多' }).click();
  const reads = requests.filter(r => r.path === accountsPath).length;
  await page.waitForTimeout(3300);
  assert.equal(requests.filter(r => r.path === accountsPath).length, reads, 'leaving stops account polling');
  dual = true; account.enabled = true;
  await page.goto('http://127.0.0.1:' + server.address().port + '/m/trading');
  const choose = trade.getByRole('button', {name:/选择交易账户，当前为/});
  const liveSwitch = () => dialog().getByRole('switch', {name:/实盘.*交易许可/});
  await expect(choose.locator('.trading-account-broker')).toHaveText(account.identity.broker);
  await expect(choose.locator('.trading-account-login')).toHaveText(account.display_login);
  await expect(choose.locator('[data-slot=badge]')).toHaveText(['MT4 模拟', 'CHF']);
  await choose.click();
  await expect(dialog().getByRole('radio', {name:/模拟/})).toBeChecked();
  await expect(liveSwitch()).not.toBeChecked();
  const connectivity = mode => dialog().getByRole('radio',{name:new RegExp(mode)}).locator('.trading-connection-lamp');
  // Connection hysteresis requires two distinct fresh snapshots after a reload.
  await refreshAccountRead();
  await expect(connectivity('模拟')).toHaveAttribute('aria-label','MT4 已连接');
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
  live.snapshot.broker_online = false;
  await refreshAccountRead();
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
  await refreshAccountRead();
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 连接异常');
  live.snapshot.broker_online = true;
  await refreshAccountRead();
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 连接中');
  await refreshAccountRead();
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
  connectionCaptureOverride.set(live.id, Date.now() - 31_000);
  await refreshAccountRead();
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已断开');
  connectionCaptureOverride.delete(live.id);
  await refreshAccountRead();
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 连接中');
  await refreshAccountRead();
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
  live.blockers = ['ACCOUNT_DISABLED'];
  for (const width of [320, 375, 412]) for (const font of [14, 21]) {
   await page.setViewportSize({ width, height: 812 });
   await page.evaluate(f => document.documentElement.style.fontSize = f+'px', font);
   for (const row of await dialog().getByRole('radio').all()) {
    const geometry = await row.evaluate(el => {
      const rect = selector => el.querySelector(selector).getBoundingClientRect();
      const broker = rect('.trading-account-broker'), login = rect('.trading-account-login'), tag = rect('.trading-account-tags');
      return { below: broker.bottom <= login.top + 1, aligned: tag.top < login.bottom && tag.bottom > login.top,
        right: tag.right, limit: el.getBoundingClientRect().right };
    });
    assert(geometry.below && geometry.right <= geometry.limit + 1, 'broker above complete account details');
      if (font === 14) assert(geometry.aligned, `account number and tags fit the second line: ${JSON.stringify(geometry)}`);
   }
   if (font === 14) {
    const heights = await dialog().locator('.trading-account-choice').evaluateAll(rows => rows.map(row => row.getBoundingClientRect().height));
    assert(heights.every(height => height >= 48 && height < 72), 'compact rows keep separate touch targets');
   }
   await shot(`account-drawer-${width}-${font}`);
  }
  await liveSwitch().click();
  await expect(dialog().getByRole('button', {name:'确认启用实盘交易'})).toBeVisible();
  await dialog().getByRole('button', {name:'取消',exact:true}).click();
  await expect(liveSwitch()).not.toBeChecked();
  assert.equal(requests.filter(r => r.path === '/api/trading/execution').length, 0);
  await liveSwitch().click();
  await dialog().getByRole('button', {name:'确认启用实盘交易'}).click();
  await expect(liveSwitch()).toBeChecked();
  await expect(connectivity('实盘')).toHaveAttribute('aria-label','MT4 已连接');
  await expect(dialog().getByRole('radio', {name:/模拟/})).toBeChecked();
  await liveSwitch().click();
  await dialog().getByRole('button', {name:'确认关闭实盘交易'}).click();
  await expect(liveSwitch()).not.toBeChecked();
  await dialog().getByRole('radio', {name:/实盘/}).click();
  await expect(dialog()).toHaveCount(0);
  await expect(channelIcon).toHaveCount(1);
  await expect(choose.locator('.trading-account-tags .trading-channel')).toHaveCount(1);
  assert(await choose.locator('.trading-account-tags .trading-channel').evaluate(icon =>
   icon.previousElementSibling?.dataset.kind === 'currency'), 'trading permission follows currency on the second account line');
  await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
  await expect(choose.locator('[data-slot=badge]')).toHaveText(['MT4 实盘','USD']);
  await trade.getByRole('tab', {name:'计划',exact:true}).click();
  await expect(trade.getByText('暂无交易计划',{exact:true})).toBeVisible();
  await trade.getByRole('tab', {name:'订单',exact:true}).click();
  await expect(trade.getByRole('button', {name:'市价开仓'})).toBeEnabled();
  await choose.click(); await dialog().getByRole('radio', {name:/模拟/}).click();
  await expect(choose).toContainText('模拟');
  assert.equal(requests.filter(r => r.path === '/api/trading/execution').length, 2);
  await expect(channelIcon).toHaveCount(1);
  await expect(trade.getByRole('button',{name:'刷新状态'})).toHaveCount(0);
  // Returning must paint the selected account before the network response.
  await choose.click(); await dialog().getByRole('radio', {name:/实盘/}).click();
  await nav.getByRole('link',{name:'更多'}).click();
  let releaseReturn;
  const waitReturn = new Promise(resolve => {releaseReturn=resolve;});
  const heldReturn = async route => {await waitReturn; await route.continue();};
  await page.route('**'+accountsPath, heldReturn);
  try {
   await open();
   await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
   await expect(trade.locator('.equity-facts dd').first()).toHaveText('10,000.00');
   await expect(channelIcon).toHaveCount(1);
   live.snapshot.equity='10050';
  } finally {releaseReturn();}
  await expect(trade.locator('.equity-facts dd').first()).toHaveText('10,050.00');
  await page.unroute('**'+accountsPath,heldReturn);
  // Reload starts a new trading session and restores the local account preference.
  await page.reload();
  await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
  await expect(trade.locator('.equity-facts dd').first()).toHaveText('10,050.00');
  dual = false;
  await page.reload();
  await expect(choose).toContainText('模拟');
  dual = true;
  await page.reload();
  await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
  await choose.click(); await dialog().getByRole('radio',{name:/模拟/}).click();
  await expect(channelIcon).toHaveCount(1);
  // A request can hang after the last successful poll while navigator is still online.
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**'+accountsPath, async route => { await held; await route.continue(); });
  await pull();
  try {
   await expect(channelIcon).toHaveCount(1);
  } finally { release(); }
  await expect(channelIcon).toHaveCount(1);
  archivedVisible=true; await page.reload();
  await choose.click();
  const accountChoices=dialog().locator('.trading-account-choice');
  await expect(accountChoices).toHaveCount(3);
  const accountOrder=await accountChoices.evaluateAll(rows=>rows.map(row=>row.querySelector('[data-kind="mode"]')?.textContent || row.querySelector('.trading-account-broker')?.textContent));
  assert.deepEqual(accountOrder,['MT4 实盘','MT4 模拟','全部归档账户'],'live, demo, then aggregate archive account');
  await dialog().getByRole('button',{name:/展开单独账户/}).click();
  const archivedOrder=await dialog().locator('.trading-account-choice [data-kind="year"]').evaluateAll(nodes=>nodes.map(node=>node.textContent));
  assert.deepEqual(archivedOrder,['2020','2012'],'individual archived accounts remain expandable and sort by latest first-order year');
  const archiveRadio=dialog().getByRole('radio',{name:/2012 年起，已归档/});
  await expect(archiveRadio).toBeVisible();
  await expect(archiveRadio.locator('[data-slot=badge]')).toHaveText(['MT4 实盘', 'USD', '2012', '已归档']);
  assert.deepEqual(await archiveRadio.locator('[data-slot=badge]').evaluateAll(nodes => nodes.map(node => node.dataset.kind)), ['mode', 'currency', 'year', 'archive']);
  for (const theme of ['light', 'dark']) {
   await page.locator('.mobile-app').evaluate((el, value) => { el.dataset.theme = value; }, theme);
   const colors = await archiveRadio.locator('[data-slot=badge]').evaluateAll(nodes => nodes.map(node => {
    const style = getComputedStyle(node);
    return `${style.color}/${style.backgroundColor}/${style.borderColor}`;
   }));
   assert.equal(new Set(colors).size, 4, `account badge categories remain visually distinct in ${theme} theme`);
  }
  for(const width of [375,412])for(const font of [14,21]){
   await page.setViewportSize({width,height:812});
   await page.evaluate(f=>document.documentElement.style.fontSize=f+'px',font);
   assert(await archiveRadio.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'archived identity with year fits row');
   await shot(`archive-account-drawer-${width}-${font}`);
  }
  await page.setViewportSize({width:375,height:812});
  await page.evaluate(()=>document.documentElement.style.fontSize='14px');
  await expect(dialog().locator('.trading-account-choice').filter({has:archiveRadio}).getByRole('switch')).toHaveCount(0);
  await archiveRadio.click();
  await expect(choose.locator('.trading-account-broker')).toContainText('NORD');
  assert.deepEqual(await choose.locator('[data-slot=badge]').allTextContents(), ['MT4 实盘', 'USD', '2012', '已归档']);
  assert.deepEqual(await choose.locator('[data-slot=badge]').evaluateAll(nodes => nodes.map(node => node.dataset.kind)), ['mode', 'currency', 'year', 'archive']);
  await expect(trade.getByText('累计已实现盈亏',{exact:true}).first()).toBeVisible();
  await expect(trade.getByRole('button',{name:'查看这段交易'})).toHaveCount(0);
  await trade.getByRole('tab',{name:'订单',exact:true}).click();
  await expect(trade.getByText('此账户已归档')).toBeVisible();
  await trade.getByRole('tab',{name:'历史',exact:true}).click();
  await expect(trade.getByText('EURUSD',{exact:true})).toBeVisible();
  await shot('archive-history-375');
  await trade.getByText('EURUSD',{exact:true}).click();
  await expect(dialog().getByText(/券商时区待核实/)).toBeVisible();
  await shot('archive-order-detail-375'); await screens('archive-order-detail-375');
  await close();
  validArchiveChart=true;
  await trade.getByText('EURUSD',{exact:true}).click();
  await dialog().getByRole('button',{name:'查看成交图表'}).click();
  if (!chartResourcesAvailable) {
   await expect(page.getByRole('alert')).toContainText('图表暂时无法加载');
   await expect(page.getByRole('button',{name:'重新加载图表'})).toBeVisible();
   await expect(page.getByRole('button',{name:'重新定位成交'})).toHaveCount(0);
   assert.deepEqual(errors,[]);
   console.log('Archive chart fallback passed: chart library is absent from this build; page reports the unavailable resource and offers retry');
   return;
  }
  await expect(page.getByRole('button',{name:'返回历史订单'})).toBeVisible({timeout:30000});
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await expect(page.getByRole('button',{name:'重新定位成交'})).toHaveAttribute('aria-pressed','true',{timeout:30000});
  await expect.poll(()=>page.evaluate(()=>{try{return MW_TEST_WIDGET.activeChart().getAllShapes().length}catch{return 0}}),{timeout:30000}).toBe(5);
  const chartFacts=()=>page.evaluate(()=>{const c=MW_TEST_WIDGET.activeChart();return {range:c.getVisibleRange(),shapes:c.getAllShapes().filter(s=>s.name==='vertical_line').map(s=>c.getShapeById(s.id).getPoints())}});
  const assertTradeVisible=async()=>{await settle();const c=await chartFacts();assert(c.shapes.flat().every(p=>!p.time||(p.time>=c.range.from&&p.time<=c.range.to)),'both trade ends visible: '+JSON.stringify(c));};
  await assertTradeVisible();
  await page.evaluate(()=>MW_TEST_WIDGET.activeChart().setResolution('1'));
  await expect.poll(()=>page.evaluate(()=>MW_TEST_WIDGET.activeChart().getAllShapes().length),{timeout:30000}).toBe(5);
  await assertTradeVisible();
  await page.screenshot({path:path.join(out,'archive-chart-located-375.png')});
  await page.getByRole('button',{name:'返回历史订单'}).click();
  await expect(dialog()).toHaveAccessibleName('历史订单详情');
  await expect(dialog()).toContainText('EURUSD');
  await close();
  await expect(trade.getByRole('tab',{name:'历史',exact:true})).toHaveAttribute('aria-selected','true');
  await expect(choose.locator('.trading-account-login')).toHaveText(archived.display_login);
  await expect(trade.getByText('EURUSD',{exact:true})).toBeVisible();
  assert.deepEqual(errors, []);
  fs.writeFileSync(path.join(out, 'proof.json'), JSON.stringify({ checks: ['CHF native money / USD risk; trading header stays stable during connection changes', 'viewport/theme/font combinations', 'native touch follows finger before release', 'system back returns from review to trading tab', 'More data entry and return', 'leaving trading stops polling', 'original fraction review', 'dirty form cancel preserves fields', 'short form viewport', 'save retry same body and key', 'approve once before explicitly starting supervision', 'unknown receipt preserves plan drafting', 'offline preserves history', 'notification plan link reads without mutations', 'archived account broker/currency/first-order-year badges in header and drawer', 'archived account read-only, realized curve, history and unresolved-time detail', 'recent trade chart entry/exit/stop markers and return to selected archived history'], errors }, null, 2));
  console.log('mobile trading browser acceptance passed: ' + out);
 } catch(error) {console.error('TEST FAILURE',error); await page.screenshot({path:path.join(out,'failure.png'),timeout:3000}).catch(()=>{}); throw error;} finally { for (const s of streams) s.end(); await context.close(); await browser.close(); server.closeAllConnections(); await new Promise(resolve => server.close(resolve)); }
})().catch(e => { console.error(e); process.exitCode = 1; });
