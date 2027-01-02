// Built mobile app with synthetic HTTP fixtures for plan editing and direct open.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { chromium, expect } = require('@playwright/test');

const dist = path.resolve(process.env.MOBILE_TRADING_DIST || 'dist');
if (process.env.MOBILE_OFFLINE_RESTART) {
  assert(fs.existsSync(path.join(dist, 'm/sw.js')), 'Missing offline shell. Run npm run build:ui first.');
}
const now = Date.now();
const quote = {bid: '1.09990', ask: '1.10010', observed_at: now, broker_time: 'fixture'};
const instrument = {symbol: 'EURUSD', version: 'v1', lot_min: '0.01', lot_step: '0.010000000',
  lot_max: '100', tick_size: '0.000010000', tick_value: '1', stop_distance: '0.00010',
  freeze_distance: '0.00010', margin_per_lot: '100', trade_allowed: true};
const account = {
  ...(process.env.MOBILE_ROLLING?{trend_pending:{format:10,required:11,current:true,missing:{}}}:{}),
  id: 'demo-entry', enabled: true, display_login: '71028456',
  identity: {broker: 'Synthetic Demo', server: 'isolated-demo', login: '••••456', environment: 'demo', currency: 'USD'},
  direct_entry: {enabled: true, risk_usd: '10', account_risk_usd: '50', daily_limit: 2, used: 0, remaining: 2},
  capture_sources: {}, blockers: [], plans: [], observed_at: now, generation: 1,
  snapshot: {complete: true, balance: '10000', equity: '10000', free_margin: '9800',
    captured_at: now, ea_online: true, broker_online: true, trading_allowed: true,
    instruments: [instrument], quotes: {EURUSD: quote},
    usd_chf_quote: {bid: '0.8', ask: '0.81', observed_at: now},
    orders: [], history: [], history_truncated: true},
  page: {orders_total: 0, pending_total: 0, history_total: 0, plans_total: 0,
    next_order_offset: null, next_history_offset: null, next_plan_offset: null},
};
const templates = [{
  template_id: 't-entry', version: 1, name: '回落保护模板', author: 'test', archived: false, created_at: now,
  body: {management_end:'until_flat', slots: [], required: ['symbol','price','sl','tp','lots'],
    steps: [
      {id: 'rule1', module: 'entry', intent: {action: 'open', order_type: 'buy', sizing: 'fixed_lots_v1'},
        condition: {kind: 'immediate', source: 'mt4_exit_v1'}, priority: 0, requires_break_even: false},
      {id: 'rule2', module: 'protection', intent: {action: 'modify', position_step: 'rule1',
        sl_policy: 'entry_break_even_v1', sizing: 'fixed_lots_v1'}, trigger: null, targets: [],
        condition: {kind: 'at_or_above', source: 'mt4_r_v1', threshold: '1'}, priority: 0, requires_break_even: false},
    ]},
}];
const requests = [];
const orders = new Map();
let directState = 'accepted', quoteAge = 0, referenceAge = 0, failQuoteRead = false, loseReceipt = false, dropRequest = false, rejectRequest = false;
let freshHoldings = false;
let captureLastBar = {};
let savedPlan;
let trendCheckError=false, trendDelay=0;
let savedVersion = 1, rejectOffset = true;
const savedPlanBody = () => ({
  id: 'plan-entry', version: savedVersion, approved_version: savedPlan?.approved_version ?? null, digest: 'a'.repeat(64),
  state: savedPlan?.state ?? 'draft', approved_spec: savedPlan?.approved_version ? savedPlan.spec : undefined, commands: [], timeline: [], conditions: [], spec: savedPlan?.spec,
  ...(process.env.MOBILE_ALLOCATION_ONLY ? {allocation:{count:3,completed:1,reserved:1,conditions:5,
    baseline:'0.70',confirmed:'0.23',pending:'0',remaining:'0.47',other_closed:'0',verified:true,
    members:[{ticket:'10',position_id:'a',baseline:'0.30',confirmed:'0.10',remaining:'0.20',pending:'0',
      verified:true,other_closed:'0',sl:'1.08',schedule:['0.10','0.10','0.10']},
      {ticket:'20',position_id:'b',baseline:'0.40',confirmed:'0.13',remaining:'0.27',pending:'0',
      verified:true,other_closed:'0',sl:'1.09',schedule:['0.13','0.13','0.14']}]}}:{}),
  broker_review: {orders: [], history: [], next_steps: [], protection_conflicts: {},
    unresolved_commands: [], quantity_difference: {}},
});
let unavailable = false, sessionState = "online";
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url, 'http://localhost');
  let raw = '';
  for await (const chunk of req) raw += chunk;
  const body = raw ? JSON.parse(raw) : undefined;
  const json = (value, status = 200) => {
    res.writeHead(status, {'Content-Type': 'application/json'});
    res.end(JSON.stringify(value));
  };
  if (url.pathname.startsWith('/api/')) requests.push({path: url.pathname, query: Object.fromEntries(url.searchParams), method: req.method, body});
  if (sessionState === "offline" && url.pathname.startsWith("/api/")) return req.socket.destroy();
  if (sessionState === "expired" && url.pathname === "/api/session") return json({},401);
  if (unavailable && url.pathname.startsWith('/api/trading/')) return json({},503);
  if (freshHoldings && url.pathname.startsWith('/api/trading/')) {
    account.observed_at = account.snapshot.captured_at = Date.now();
    if(process.env.MOBILE_ENTRY_PREVIEW) quote.observed_at=Date.now();
  }
  if (url.pathname === '/api/settings/mobile-display' && process.env.MOBILE_EXIT_FOLLOWUP==='1')
    return json({timezone:'America/New_York'});
  if (url.pathname === '/api/session') return json({csrf: 'test', subject: 'admin'});
  if (url.pathname === '/api/health') return json({version: 'fixture', ntfy_configured: false, delivery_enabled: false});
  if (url.pathname === '/api/settings/notifications') return json({system_quiet_enabled: true, quiet_start: '23:00', quiet_end: '07:00', timezone: 'Asia/Shanghai'});
  if (url.pathname === '/api/trading/accounts') return json({items: [account]});
  if (url.pathname === '/api/trading/accounts/summary') return json({items: [{...account, plans: []}]});
  if (url.pathname === '/api/trading/state' || url.pathname === '/api/trading/overview') return json(account);
  if(url.pathname==='/api/trading/trend-preview'){
    const {points,latest,count,revision_id,timeframe,ohlc}=body;
    if(trendDelay)await new Promise(resolve=>setTimeout(resolve,trendDelay));
    if(trendCheckError)return json({detail:{code:'ANALYSIS_INPUT_PENDING',message:'趋势线区间缺柱'}},409);
    assert.equal(body.account_id,account.id);
    assert.equal(body.tick,instrument.tick_size);
    assert(ohlc.length===2&&ohlc.every(row=>row.length===4));
    const [a,b]=points;
    const step=(timeframe==='D1'?24:4)*3600000;
    const distance=timeframe==='D1'?1:Math.round((b.start-a.start)/step)-
      (process.env.MOBILE_LONG_LINE_ONLY && count>512?12:0);
    assert(distance>0);
    return json({latest,count,revision_id,timeframe,value:String(+a.price+(+b.price-a.price)*(count-1)/distance)});
  }
  if (url.pathname === '/api/market-data/resolve') return json({id:'exit-fixture',frames:['M1','M5','M15','M30','H1','H4','D1','W1','MN']});
  if (url.pathname === '/api/market-data/composites/exit-fixture/chart') {
    const daily=url.searchParams.get('timeframe')==='D1';
    const step = (daily?24:4) * 3600000;
    const boundary = Math.floor(now / step) * step;
    if(daily){
      // New York 17:00 moves from 22 to 21 UTC across the spring weekend.
      const starts=["2026-03-04T22:00Z","2026-03-05T22:00Z","2026-03-08T21:00Z","2026-03-09T21:00Z"];
      return json({bars:[...starts.map((stamp,i)=>({start:Date.parse(stamp),end:Date.parse(stamp)+step,
        open:"1.09900",complete:i!==3||process.env.MOBILE_MANAGED_EXIT_ONLY==="1",high:(1.102+i*.001).toFixed(5),low:"1.09600",close:"1.10200",source_confirmed:true})),
        {start:Date.parse("2026-03-11T21:00Z"),end:Date.parse("2026-03-12T21:00Z"),source_confirmed:false},
        {start:Date.parse("2026-03-12T21:00Z"),end:Date.parse("2026-03-13T21:00Z"),source_confirmed:true,time_closed:false}]});
    }
    if (process.env.MOBILE_LONG_LINE_ONLY === '1') {
      const before = Number(url.searchParams.get('before'));
      const bars=Array.from({length:520},(_,i)=>{
        const start=boundary-(520-i+(i<8?12:0))*step;
        return {start,end:start+step,open:'1.09900',high:(1.09981+i/100000).toFixed(5),
          low:'1.09600',close:'1.09950',source_confirmed:true,complete:true};
      });
      return json({bars:bars.filter(row=>row.end<=before).slice(-512)});
    }
    if(process.env.MOBILE_TREND_EDITOR) {
      const before=Number(url.searchParams.get('before'));
      const price=i=>1.1+Math.sin(i/4)*0.00094+Math.cos(i/1.1)*0.00047;
      const bars=Array.from({length:88},(_,i)=>{
        const start=boundary-(88-i)*step, o=price(i-1), c=price(i);
        return {start,end:start+step,open:o.toFixed(5),close:c.toFixed(5),
          high:(Math.max(o,c)+0.00027).toFixed(5),low:(Math.min(o,c)-0.00024).toFixed(5),
          source_confirmed:true,time_closed:true,complete:true};
      });
      return json({bars:bars.filter(b=>b.end<=before)});
    }
    if(process.env.MOBILE_ENTRY_PREVIEW){
      const before=Number(url.searchParams.get('before'));
      if(before<=boundary-36*step){
        return json({bars:before<boundary-36*step?[]:Array.from({length:512},(_,i)=>({
          start:before-(512-i)*step,end:before-(511-i)*step,open:'1.07000',high:'1.10500',low:'1.01000',close:'1.08000',
          complete:true,source_confirmed:true,time_closed:true}))});
      }
      const closes=[2,4,1,3,6,4,5,8,6,7,3,1,-2,0,-4,-6,-4,-5,-2,1,-1,2,5,3,4,2,0,-3,-2,-4,-1,1,3,2,1,0];
      if(process.env.MOBILE_CHART_COLD_WARM)closes.unshift(...Array(476).fill(0));
      const price=n=>(1.1+n*.0001).toFixed(5);
      return json({bars:closes.map((c,i)=>{
        const o=closes[i-1]??0;
        return {start:boundary-(closes.length-i)*step,end:boundary-(closes.length-1-i)*step,open:price(o),close:price(c),
          high:price(Math.max(o,c)+1),low:price(Math.min(o,c)-1),source_confirmed:true,time_closed:true,
          complete:i<closes.length-1,session_conflict:false};
      })});
    }
    return json({bars:Array.from({length:36}, (_, index) => ({
      start:boundary - (36-index)*step, end:boundary - (35-index)*step,
      open:'1.09900', high:'1.10500', low:'1.09600', close:'1.10200', source_confirmed:true,complete:true,
      ...(index===35?captureLastBar:{}),
    }))});
  }
  if (url.pathname === '/api/trading/plans/fixture-manager') return json(account.plans[0]);
  if (url.pathname === '/api/trading/plans/plan-entry') return json(savedPlanBody());
  if (url.pathname === '/api/trading/templates') {
    if(process.env.MOBILE_LIBRARY_ONLY && req.method==='POST'){
      if(body.expected_version===1&&!body.archive){
        templates.push({...templates[0],template_id:body.template_id,version:2,name:'另一页面更新'});
        return json({detail:{code:'VERSION_CONFLICT',message:'模板版本已变化'}},409);
      }
      return json({...templates[0],name:body.name??templates[0].name,template_id:body.template_id||'new-id',
        version:body.expected_version+1,archived:!!body.archive});
    }
    const cursor = Number(url.searchParams.get('cursor') || 0);
    return json({items: cursor ? [] : templates, next_cursor: null});
  }
  if (url.pathname === '/api/trading/opening-context') return json({status:'closed',clock:'first_recovery_v1',start:now+3600000,
    reference:{source:'mt4',bid:'1.07000',ask:'1.07010',at:now-86400000},market:true,pip:'0.0001'});
  if (url.pathname === '/api/trading/plans' && req.method === 'POST') {
    if(process.env.MOBILE_ALL_HOURS && body.spec.steps.length && rejectOffset){
      rejectOffset=false;
      return json({detail:{code:'ANALYSIS_INPUT_PENDING',message:'等待参考柱'}},409);
    }
    savedVersion = (process.env.MOBILE_ALL_HOURS || body.spec.management_rules || process.env.MOBILE_QUALITY) ? body.expected_version + 1 : 1;
    savedPlan = {spec: body.spec};
    if(process.env.MOBILE_OPENING_ONLY){
      savedVersion=body.expected_version+1;
      const choice=body.opening_choice;
      if(choice)savedPlan.spec.opening_policy_v3={choice,clock:choice.clock,order_type:'sell_stop',symbol:'EURUSD',expected:now+3600000,
        ...(body.spec.steps[0].initial_stop_v1?{dynamic_stop:true,risk_reference:{sl:'1.10700',end:now-86400000},risk:'0.04000',a:'0.00100'}:{}),
        deadline:now+86400000,limit:'1.06600',...(choice.overflow==='retest'?{retest:'1.06600',boundary:'1.06450'}:{}),
        reference:{source:'mt4',bid:'1.07000',ask:'1.07010',at:now-86400000}};
    }
    if(process.env.MOBILE_QUALITY && savedVersion===1){
      savedPlan.spec.steps[0].condition.signal.quality={policy:'unverified',reason:'TAIL_MISSING'};
    }
    if (body.spec.management_rules) account.plans = [savedPlanBody()];
    return json(savedPlanBody());
  }
  if (url.pathname === '/api/trading/scale/estimate') {
    return json({replay:body.replay_days ? {rows:[{day:now-86400000,index:1,target:{price:'1.0944'},
      reason:'ASSUMED_FILL_SL'},{day:now,index:2,reason:'ORDER_UNKNOWN',possible_lots:['0','0.02']}]} : undefined,
      as_of:now, distance:'0.003', assumed:true, atr:'0.003', bar_end:now-60000,
      timeframe:body.mode==='daily'?'D1':'H4',bid:'1.09800',ask:'1.09810',pending_risk:'0',available_risk:'25',
      reference:{price:'1.101',sl:'1.098',end:now-60000,atr:'0.003',shape:{body:'0.001',upper:'0.002',lower:'0.001',span:'0.004',rising:true}},
      current:{giveback:'6',floating:'0', stopped:'-5',risk:'5'},allocation:{reachable:'0.03',paths:[{count:2,lots:'0.03',includes_once:false}]},
      rows:[{lots:'0.02',price:'1.101',sl:'1.098',before:{giveback:'6'},after:{average:'1.100',lots:'0.03',giveback:'12',risk:'11',after:'-6',stopped:'-11'},remaining:'19'}]});
  }
  if(url.pathname==='/api/trading/entry-stop' && process.env.MOBILE_WATCH_TIMING)
    return json({estimated_at:Date.now(),trend:{price:'1.09800'},budget:{lots:'0.03',worst_risk:'27.08'}});
  if(url.pathname==='/api/trading/entry-stop')return json({budget:{lots:'0.01',worst_risk:'9.08'},sl:'1.10700',start:(Math.floor(now/14400000)-2)*14400000,end:(Math.floor(now/14400000)-1)*14400000,high:'1.10640',low:'1.09800'});
  if(url.pathname==='/api/trading/entry-offset') {
    if(process.env.MOBILE_CAPTURE_GUARD) {
      if(body.period===7)await new Promise(resolve=>setTimeout(resolve,950));
      return json({atr:body.period===7?'0.00800':'0.00200',end:Math.floor(now/14400000)*14400000});
    }
    return json({atr:'0.00200',end:now-86400000});
  }
  if (url.pathname === '/api/trading/preview-entry') {
    const activation = process.env.MOBILE_OPENING_ONLY || process.env.MOBILE_START_RECOVERY || (savedPlan.spec.steps[0].condition?.capture && !process.env.MOBILE_PROTECTION_REOPEN) ? {enabled:true,token:'review',expires:Date.now()+300000} : undefined;
    if (savedPlan.spec.split_entry) return json({issues: [], version:1, digest:'a'.repeat(64),
      split_budget:{status:'estimated', initial_risk_usd:'11.50', account_risk_usd:'25.50', margin:'50', currency:'USD'}});
    return json({activation,...(savedPlan.spec.opening_policy_v3?.dynamic_stop?{opening_estimates:[
      {branch:'original',sl:'1.10700',price:'1.06700',lots:'0.01',worst_risk:'40.08',historical:true}]}:{}),plan_id:'plan-entry', issues: [], version: savedVersion, approved_version: null, digest: 'a'.repeat(64),
      ...(process.env.MOBILE_PROTECTION_REOPEN==='shared'?{exit_queue:{maximum:2,remaining_portions:2,
        rules:[{step_id:'profit',targets:1,ahead:1,commands:1,seconds:30,default_seconds:30,
          suggested_seconds:30,source:'composite',max_spread:'0.1',max_deviation:'0.2'}]}}:{}),
      review_digest: 'd'.repeat(64), immediate: ['entry'], ticket: '', lots: '', entry: '', initial_sl: '',
      steps: [{step_id: 'entry', state: 'pending', module: 'entry', ...(process.env.MOBILE_TOUCH?{lots:'0.10',allocation:['0.03','0.03','0.04'],worst_risk:'32'}:{}), ...(savedPlan.spec.steps[0].condition?.capture ?
        {estimated_at:now, reference_end:now-3600000, lots:'0.020000000', worst_risk:'9.72500'}:{})}]});
  }
  if (url.pathname === '/api/trading/preview') {
    const spec = savedPlan.spec;
    const holdings = Object.fromEntries([...Object.keys(spec.external ?? {}), ...Object.keys(spec.positions ?? {})]
      .map(alias => [alias, {ticket: 'fixture-holding', lots: '0.10', entry: '1.09800', sl: '1.09500',
        initial_sl: '1.09500', basis: 'adoption', prior: []}]));
    const steps = spec.steps.map(step => ({step_id: step.id, module: step.module,
      alias: step.intent.position_step ?? step.trigger, state: 'waiting', side: 'Bid', comparison: '≥', level: '1.10100'}));
    return json({...savedPlanBody(), issues: [], holdings, steps, immediate: [], review_digest: 'c'.repeat(64)});
  }
  if(process.env.MOBILE_ALL_HOURS && url.pathname==='/api/trading/approve-entry')
    return json({detail:{code:'VERSION_CONFLICT',message:'计划版本已变化'}},409);
  if (process.env.MOBILE_START_RECOVERY && url.pathname.endsWith('/approve-and-start')) return json({},503);
  if (process.env.MOBILE_START_RECOVERY && url.pathname.endsWith('/requests/lookup')) {
    savedPlan.state='active';
    savedPlan.approved_version=1;
    account.plans=[savedPlanBody()];
    return json({found:true});
  }
  if (url.pathname.endsWith('/approve-and-start') || url.pathname === '/api/trading/approve-entry' || url.pathname === '/api/trading/control') {
    const start = url.pathname.endsWith('/control') || url.pathname.endsWith('/approve-and-start');
    if (url.pathname.endsWith('/approve-and-start')) {savedPlan.state='active';savedPlan.approved_version=1;}
    return json({...savedPlanBody(), approved_version: 1, approved_spec: savedPlan.spec,
      state: start ? 'active' : 'approved',
      entry_preparation: {mode: savedPlan.spec.split_entry ? 'split' : savedPlan.spec.steps[0].condition?.capture ? 'capture' : 'pending',
        started_at: start ? Date.now() : null}});
  }
  if (url.pathname === '/api/trading/direct-open' && req.method === 'GET') {
    if (failQuoteRead) return json({}, 500);
    const quotes = Object.fromEntries(Object.entries(account.snapshot.quotes).map(([symbol, value]) =>
      [symbol, {...value, observed_at: Date.now() - quoteAge}]));
    const command = orders.get(url.searchParams.get('request_key'));
    return json({
      snapshot: {...account.snapshot, captured_at: Date.now(), quotes, references: Object.fromEntries(Object.entries(quotes).map(([sym,q])=>[sym,{...q, observed_at: Date.now()-referenceAge}]))}, enabled: account.enabled, observed_at: Date.now(), direct_entry: {...account.direct_entry, current_risk_usd: '24'},
      limits: {EURUSD: {spread: '0.00030', deviation: '0.00020'}, XAUUSD: {spread: '1.50', deviation: '1.00'}},
      request_not_accepted: dropRequest && !command && url.searchParams.has('quote_observed_at'),
      blockers: account.blockers, command: command ? {...command, state: directState,
        result: directState === 'succeeded' ? {order: {symbol: command.payload.symbol, order_type: command.payload.order_type,
          lots: '0.06', open_price: '1.10012', ticket: 'fixture-fill'}} : null} : null,
    });
  }
  if (url.pathname === '/api/trading/direct-open' && req.method === 'POST') {
    if (dropRequest) return json({}, 503);
    if (rejectRequest) return json({detail:{code:'DEVIATION_LIMIT',message:'报价偏差超限'}}, 409);
    account.direct_entry.used += 1;
    account.direct_entry.remaining = Math.max(0, account.direct_entry.daily_limit - account.direct_entry.used);
    const command = {id: 'direct-command-12345678', account_id: account.id, request_id: body.idempotency_key,
      plan_id: 'hidden-direct-plan', version: 1, step_id: 'entry', state: 'accepted',
      payload: {action: 'open', symbol: body.symbol, order_type: body.order_type, sl: body.sl,
        max_loss_usd: body.risk_usd}, expires_at: now + 30000, updated_at: now, result: null};
    if(process.env.MOBILE_TOUCH)command.entry_progress={
      parts:3, planned:'0.07',filled:'0.02',pending:'0',unsent:'0.03',unknown:'0.02',triggered:true,verified_at:now,
      orders:[{index:1,lots:'0.02',ticket:'fixture-1',status:'position',sl:'1.10100',price:'1.09990'},
        {index:2,lots:'0.02',status:'unknown'},{index:3,lots:'0.03',status:'unsent'}],
    };
    orders.set(body.idempotency_key, command);
    return loseReceipt ? json({}, 503) : json(command);
  }
  if (url.pathname.startsWith('/api/')) return json({}, 404);
  let file = path.join(dist, decodeURIComponent(url.pathname));
  if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
  if (!fs.existsSync(file) && url.pathname.startsWith('/m')) file = path.join(dist, 'm/index.html');
  if (!file.startsWith(dist + path.sep) || !fs.existsSync(file)) { res.writeHead(404); return res.end(); }
  if(process.env.MOBILE_WORKFLOW_CACHE && /\.(js|css)$/.test(file)) res.setHeader('Cache-Control','public,max-age=3600');
  res.writeHead(200, {'Content-Type': {'.js': 'application/javascript', '.css': 'text/css', '.html': 'text/html'}[path.extname(file)] || 'application/octet-stream'});
  res.end(fs.readFileSync(file));
});

(async () => {
  if (process.env.MOBILE_OFFLINE_RESTART) {
    assert(fs.existsSync(path.join(dist, 'm/sw.js')), 'Missing m/sw.js. Run node scripts/build-mobile-shell.mjs after build:ui');
  }
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch({executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const context = await browser.newContext({viewport: {width: 375, height: 812}, isMobile: true, hasTouch: true, serviceWorkers: process.env.MOBILE_OFFLINE_RESTART ? 'allow' : 'block'});
  const page = await context.newPage();
  const errors = [];
  const waitForServiceWorkerReady = () => page.evaluate(() => new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('service worker did not become ready within 15 seconds')), 15000);
    navigator.serviceWorker.ready.then(() => {
      clearTimeout(timer);
      resolve();
    }, error => {
      clearTimeout(timer);
      reject(error);
    });
  }));
  page.on('pageerror', error => errors.push(error.message));
  const dialog = () => page.getByRole('dialog').last();
  const editor = page.locator('.plan-entry-page');
  const back = () => page.evaluate(() => dispatchEvent(new Event('mw-mobile-back', {cancelable: true})));
  const moduleTrigger = name => editor.locator(`[data-module="${name}"] .plan-editor-trigger`);
  const symbolPicker = editor.getByRole('combobox', {name: '品种', exact: true});
  const sidePicker = editor.locator('.entry-side');
  const selectSide = label => sidePicker.getByRole('button',{name:label}).click();
  const entryMode = label => editor.locator('.entry-modes').getByRole('button',{name:label,exact:true});
  async function pick(field, value) {
    await field.click();
    await page.getByRole('option', {name: value, exact: true}).click();
  }
  const reviewPlan = (view = editor) => view.getByRole('button', {name: '审阅计划', exact: true});
  const saveDraft = () => editor.getByRole('button', {name: '保存草稿', exact: true});
  try {
    await page.goto(`http://127.0.0.1:${server.address().port}/m/trading`);
    if (process.env.MOBILE_OFFLINE_RESTART) {
      await waitForServiceWorkerReady();
    }
    const overviewTab = page.getByRole('tab', {name: '概览', exact: true});
    const plansTab = page.getByRole('tab', {name: '计划', exact: true});
    const createPlan = page.getByRole('button', {name: '新建交易计划', exact: true});
    if (process.env.MOBILE_WORKFLOW_CACHE || process.env.MOBILE_OFFLINE_RESTART) {
      await expect(overviewTab).toBeVisible();
      await expect(page.getByText('71028456').first()).toBeVisible();
      await expect.poll(()=>page.evaluate(()=>new Promise(resolve=>{
        const req=indexedDB.open("mw-mobile");
        req.onerror=()=>resolve(false);
        req.onsuccess=()=>{
          const db=req.result;
          if(!db.objectStoreNames.contains("records")){db.close();resolve(false);return;}
          const tx=db.transaction("records","readonly");
          const records=tx.objectStore("records");
          const keys=records.getAllKeys(),values=records.getAll();
          tx.oncomplete=()=>{
            db.close();
            resolve(keys.result.some((k,i)=>Array.isArray(k)&&k.at(-1)==="trading-accounts"&&
              JSON.stringify(values.result[i]).includes("71028456")));
          };
        };
      }))).toBe(true);
      if (process.env.MOBILE_OFFLINE_RESTART && !process.env.MOBILE_WORKFLOW_CACHE) {
        const login = page.getByRole("button", {name:"登录", exact:true});
        const accountLabel = page.locator(".trading-account-login").first();
        const before = requests.length;
        for (let attempt = 0; attempt < 3 &&
             !await page.evaluate(() => !!navigator.serviceWorker.controller); attempt++) {
          await page.reload();
          await page.waitForTimeout(250);
        }
        assert(await page.evaluate(() => !!navigator.serviceWorker.controller));
        sessionState = "offline";
        await context.setOffline(true);
        const cachedShell = await page.reload();
        assert(cachedShell.fromServiceWorker());
        await expect(accountLabel).toHaveText("71028456");
        await expect(page.locator(".trading-assets").first()).toHaveAttribute("data-stale", "true");
        sessionState = "expired";
        await context.setOffline(false);
        const expired = page.waitForResponse(r=>new URL(r.url()).pathname==="/api/session" && r.status()===401);
        await page.reload();
        await expired;
        await expect(login).toBeVisible();
        await expect(accountLabel).toHaveCount(0);
        sessionState = "offline";
        const disconnected = page.waitForEvent("requestfailed", r=>new URL(r.url()).pathname==="/api/session");
        await page.reload();
        await disconnected;
        await expect(login).toBeVisible();
        await expect(login).toBeEnabled();
        await expect(accountLabel).toHaveCount(0);
        assert(!requests.slice(before).some(r=>r.path.startsWith("/api/trading/") && r.method!=="GET"));
        assert.deepEqual(errors, []);
        console.log("Cold offline load and session expiry isolation passed");
        return;
      }
      unavailable = !process.env.MOBILE_OFFLINE_RESTART;
      const installed = !!process.env.MOBILE_OFFLINE_RESTART;
      if (installed) {
        sessionState = "offline";
        await context.setOffline(true);
      }
      for(let run=0;run<3;run++){
        const samples=[];
        for(let i=0;i<Number(process.env.MOBILE_WORKFLOW_CACHE);i++){
          const switchTab=!!process.env.MOBILE_CACHE_SWITCH;
          if (switchTab) {
            await page.getByRole('link',{name:'更多',exact:true}).click();
            await expect(overviewTab).toHaveCount(0);
          } else {
            const response = await page.reload();
            if (installed) assert(response.fromServiceWorker());
          }
          samples.push(await page.evaluate(async switchTab=>{
            const start=switchTab ? performance.now() : 0;
            if(switchTab) document.querySelector('a[href="/m/trading"]').click();
            while(!document.body?.innerText.includes('71028456')) {
              if(performance.now()-start>3000) throw new Error('no cached trading account');
              await new Promise(requestAnimationFrame);
            }
            await new Promise(requestAnimationFrame);
            return performance.now()-start;
          },switchTab));
          if (installed) {
            await expect(page.locator(".trading-assets").first()).toHaveAttribute("data-stale","true");
          }
        }
        samples.sort((a,b)=>a-b);
        console.log('cache ms',samples.length,samples[Math.floor(samples.length/2)],samples[Math.ceil(samples.length*.95)-1],samples.at(-1));
      }
      return;
    }
    if(process.env.MOBILE_LIBRARY_ONLY){
      const spec={title:'示例计划',steps:templates[0].body.steps,expires_at:now+600000};
      account.plans=[{...savedPlanBody(),spec,approved_spec:spec,approved_version:1,state:'active'}];
      const sample=structuredClone(templates[0]);
      sample.body.steps.push({module:'exit',intent:{action:'close',original_fraction:'0.5'},condition:{source:'mt4_r_v1',threshold:'2'}});
      templates.push({...sample,name:'保本后减半',template_id:'second'});
      await page.reload();
      await plansTab.tap();await createPlan.tap();
      await dialog().getByRole('button',{name:/从模板创建/}).click();
      const btn=name=>editor.getByRole('button',{name});
      await btn(/保本后减半/).click();
      await expect(btn(/保本后减半/)).toHaveAttribute('aria-pressed','true');
      await expect(editor).toContainText('平仓 · 2R 平原仓 50%');
      const out=process.env.MOBILE_TRADING_OUTPUT;
      for(const width of [320,375,412])for(const theme of ['light','dark'])for(const font of [14,21]){
        await page.setViewportSize({width,height:812});
        await page.evaluate(({theme,font})=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=font+'px';},{theme,font});
        assert(await editor.locator('.plan-entry-scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1));
        if(out)await page.screenshot({animations:'disabled',path:path.join(out,'library-'+[width,theme,font].join('-')+'.png')});
      }
      await btn('管理模板').click();
      await btn('新建模板').click();
      await editor.getByLabel('模板名称').fill('新模板');
      await pick(editor.getByRole('combobox',{name:'规则来源'}),'示例计划 · v1');
      await btn('保存模板').click();
      await btn(/新模板.*编辑/).click();
      await pick(editor.getByRole('combobox',{name:'规则来源'}),'示例计划 · v1');
      await btn('保存为新版本').click();
      await expect(btn('保存为新版本')).toBeDisabled();
      await btn('重新加载模板').click();
      await expect(editor).toContainText('另一页面更新 · v2');
      await expect(editor.getByLabel('模板名称')).toHaveValue('新模板');
      await btn('保存为新版本').click();
      await btn(/新模板.*编辑/).click();
      await btn('归档此模板').click();
      await btn('确认归档').click();
      await expect(editor).toHaveAccessibleName('管理模板');
      await back();await expect(editor).toHaveAccessibleName('从模板创建');
      const writes=requests.filter(r=>r.path.startsWith('/api/trading/')&&r.method==='POST');
      assert.deepEqual(writes.map(r=>[r.path,r.body.expected_version]),[0,1,2,3].map(v=>['/api/trading/templates',v]));
      assert.equal(writes[3].body.archive,true);
      assert(writes.slice(0,3).every(r=>r.body.source_version===1));
      assert.deepEqual(errors,[]);
      console.log('Template library layout, selection, create, version, archive and back passed');
      return;
    }
    async function newRulePlan(extraSymbol=false) {
      account.entry_editor_v1 = true;
      account.capture_sources = account.exit_sources =
        {EURUSD:{composite_id:'exit-fixture',revision_id:'confirmed-v1',calendar:'ny17'}};
      if(extraSymbol) {
        account.capture_sources.BTCUSD={composite_id:'mt4-btc:fixture',revision_id:'btc-v1',calendar:'utc0'};
        account.snapshot.instruments=[instrument,{...instrument,symbol:'BTCUSD',tick_size:'0.01'}];
      }
      account.plans=[];
      await page.reload();
      await plansTab.tap();
      await createPlan.tap();
      await dialog().getByRole('button',{name:/^新建计划/}).click();
      if(extraSymbol)await pick(symbolPicker,'EURUSD');
      await selectSide('做空');
      await moduleTrigger('entry').click();
    }
    const shot=async name=>{
      const out=process.env.MOBILE_TRADING_OUTPUT;
      if(!out)return;
      fs.mkdirSync(out,{recursive:true});
      await page.screenshot({animations:'disabled',path:path.join(out,name+'.png')});
    };
    if(process.env.MOBILE_TOUCH || process.env.MOBILE_TOUCH_CAPS){
      account.touch_entry_v1=true;
      const gtc={required:12,admitted:true,missing:[]};
      const symbolCaps={gtc:{kinds:['buy_limit','sell_limit','buy_stop','sell_stop'],rolling:true,can_submit:true}};
      account.trend_pending={format:12,required:11,current:true,admitted:true,
        missing:{sell_stop:['pending_expiry_v1']},gtc,symbols:{EURUSD:symbolCaps}};
      account.opening_editor_v2=true;
      account.blockers=[];
      const parts=page.getByRole('textbox',{name:'下单份数',exact:true});
      gtc.reason='请核对 MT4 终端和桥接的长期挂单及票据能力';
      gtc.missing=['file_pending_gtc_v1'];
      account.trend_pending.missing={sell_stop:[]};
      await newRulePlan();
      await editor.getByLabel('挂单目标价',{exact:true}).fill('1.09800');
      await editor.getByLabel('初始止损（必填）',{exact:true}).fill('1.10100');
      await expect(editor).toContainText('长期挂单及票据能力，可先保存草稿');
      await reviewPlan().click();
      await expect(editor).toHaveAccessibleName('审阅计划');
      await expect(editor).toContainText('长期挂单及票据能力');
      assert.equal(savedPlan.spec.steps.length,0);
      delete gtc.reason;
      gtc.missing=[];
      account.trend_pending.missing={sell_stop:['pending_expiry_v1']};
      await newRulePlan();
      const started=performance.now();
      await expect(parts).toHaveValue('3');
      await expect(editor).not.toContainText('可先保存草稿');
      await expect(editor.locator('#plan-hours,#plan-days,[aria-label="触发方式"],[aria-label="错过入场"]')).toHaveCount(0);
      await editor.getByLabel('挂单目标价',{exact:true}).fill('1.09800');
      await editor.getByLabel('初始止损（必填）',{exact:true}).fill('1.10100');
      await pick(editor.locator('#plan-sizing'),'固定手数');
      await editor.locator('#plan-lots').fill('0.10');
      await expect(editor).toContainText('0.03 + 0.03 + 0.04');
      await parts.fill('11');
      await expect(editor).toContainText('请输入 1–10 份');
      await parts.fill('3');
      await shot('touch-plan');
      if(process.env.MOBILE_TOUCH_CAPS){
        await reviewPlan().click();
        await expect(editor).toHaveAccessibleName('审阅计划');
        console.log('指定价填写至审阅（自动化 ms）',Math.round(performance.now()-started));
        assert.equal(savedPlan.spec.entry_policy.mode,'touch_v1');
        assert.equal(savedPlan.spec.steps[0].intent.order_type,'sell_stop');
        symbolCaps.gtc.rolling=false;
        symbolCaps.gtc.rolling_reason='请核对趋势线账户准入和行情源';
        await newRulePlan();
        await entryMode('趋势线').click();
        await expect(editor).toContainText('请核对趋势线账户准入和行情源，可先保存草稿');
        await entryMode('指定价格').click();
        await expect(editor).not.toContainText('可先保存草稿');
        assert.deepEqual(errors,[]);
        console.log('GTC and legacy deadline capabilities remain independent');
        return;
      }
      await moduleTrigger('add').click();
      await editor.getByRole('button',{name:'盘中突破',exact:true}).click();
      const scale=editor.locator('.scale-policy-fields');
      await expect(scale.getByRole('textbox',{name:'下单份数'})).toHaveValue('3');
      await expect(scale.getByLabel('周期回撤反转')).toHaveCount(0);
      await expect(scale.getByText('越价允许补入')).toHaveCount(0);
      await editor.getByRole('button',{name:'移除加仓'}).click();
      await moduleTrigger('exit').click();
      await editor.getByRole('button',{name:'添加平仓规则'}).click();
      const cancelRemaining=editor.getByRole('checkbox',{name:'全平时撤销首仓剩余挂单'});
      await expect(cancelRemaining).not.toBeChecked();
      await cancelRemaining.click();
      await expect(page.getByText(/撤单确认前仍可能成交，新成交不追加平仓/)).toBeVisible();
      await page.getByLabel('触发值',{exact:true}).fill('3');
      await editor.getByRole('button',{name:'完成',exact:true}).click();
      await moduleTrigger('entry').click();
      await reviewPlan().click();
      await expect(editor).toHaveAccessibleName('审阅计划');
      await expect(editor).toContainText('外部通知未配置');
      await expect(editor).toContainText('实际 3 份');
      await expect(editor).toContainText('撤单前新成交不追加平仓');
      assert.equal(savedPlan.spec.steps[1].cancel_entry_remainder,true);
      assert.deepEqual(savedPlan.spec.steps[1].targets,['entry']);
      await shot('touch-review');
      const spec=savedPlan.spec;
      assert.deepEqual(spec.entry_policy,{mode:'touch_v1',parts:3});
      assert.equal(spec.management_end,'until_flat');
      assert.equal(spec.expires_at,null);
      for(const key of ['entry_deadline','entry_terms','opening_choice','opening_policy_v2','opening_policy_v3'])assert(!(key in spec));
      assert(!requests.some(r=>r.path.endsWith('/opening-context')));
      account.candle_stop_v1=true;
      for(const mode of ['趋势线','回撤捕捉']){
        await newRulePlan();
        await entryMode(mode).click();
        await expect(editor.locator('[aria-label="触发方式"],[aria-label="错过入场"]')).toHaveCount(0);
        await parts.fill('4');
        await saveDraft().click();
        await expect(editor).toContainText('草稿已保存');
        assert.deepEqual(savedPlan.spec.entry_policy,{mode:'touch_v1',parts:4});
        assert.equal(savedPlan.spec.entry_draft_v1.onClose,false);
        if(mode==='趋势线')assert.equal(savedPlan.spec.entry_draft_v1.trend_pending_v1.missed,'wait');
        assert(!('entry_deadline' in savedPlan.spec));
      }
      account.plans=[];
      account.snapshot.orders=[];
      await page.reload();
      await page.getByRole('tab',{name:'订单',exact:true}).click();
      await page.getByRole('button',{name:'市价开仓',exact:true}).click();
      const direct=page.getByRole('region',{name:'市价开仓'});
      await expect(parts).toHaveValue('1');
      await parts.fill('4');
      await direct.getByRole('button',{name:'返回订单'}).click();
      await page.getByRole('button',{name:'市价开仓',exact:true}).click();
      await expect(parts).toHaveValue('1');
      await direct.locator('.sell').first().click();
      await direct.getByRole('textbox',{name:'止损价',exact:true}).fill('1.10100');
      await parts.fill('3');
      await expect(direct).toContainText('各份可能成交价不同');
      await shot('touch-direct');
      await direct.locator('.direct-open-submit').click();
      await expect.poll(()=>requests.find(r=>r.path.endsWith('/direct-open')&&r.method==='POST')?.body.entry_policy).toEqual({mode:'manual_v1',parts:3});
      const progress=direct.getByLabel('逐票进度');
      await expect(progress).toContainText('未决 0.02 手');
      await progress.locator('summary').click();
      await expect(progress).toContainText('fixture-1');
      await expect(progress).toContainText('第 3 份 · 0.03 手 · 未派发');
      await expect(direct.locator('.direct-open-submit')).toBeDisabled();
      await shot('touch-progress');
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth),false);
      assert.deepEqual(errors,[]);
      console.log('Touch GTC, drafts, allocation and manual partial progress passed');
      return;
    }
    if(process.env.MOBILE_TREND_EDITOR){
      const line=page.locator('.trend-editor');
      const plot=line.locator('.trade-plot');
      const canvas=line.locator('.trade-canvas[data-ready="true"]');
      const button=name=>line.getByRole('button',{name,exact:true});
      const pos=async()=>Number(await plot.getAttribute('data-current'));
      const apply=button('使用这条趋势线');
      const ready=async()=>{
        await expect(canvas).toBeVisible();
        await expect(plot).toHaveAttribute('aria-busy','false');
      };
      const changeTheme=async(width,theme,font,height=812)=>{
        await page.setViewportSize({width,height});
        await page.evaluate(({theme,font})=>{
          document.querySelector('.mobile-app').dataset.theme=theme;
          document.documentElement.style.fontSize=font+'px';
        },{theme,font});
        await page.waitForTimeout(120);
      };
      const primary=line.locator('.trend-primary');
      if(process.env.MOBILE_WATCH_TIMING){
        account.watch_v1=account.touch_entry_v1=account.opening_editor_v2=true;
        account.trend_pending={format:14,current:true,gtc:{admitted:true,required:12,missing:[]},
          symbols:{EURUSD:{trade_allowed:true,gtc:{can_submit:true,rolling:true,kinds:['buy_stop','sell_stop']}}}};
        await newRulePlan();
        await editor.getByRole('button',{name:'放大价格预览'}).click({timeout:4000});
        await dialog().getByRole('button',{name:'编辑锚点'}).click();
        await ready();
        const start=performance.now();
        await button('确认起点 A').tap();
        await button('确认终点 B').tap();
        await apply.tap();
        for(const [id,value] of [['lots','0.03'],['sl','1.10700'],['loss','50'],['risk','100']])
          await editor.locator('#plan-'+id).fill(value,{timeout:4000});
        await expect(reviewPlan()).toBeEnabled();
        await reviewPlan().click();
        await expect(editor).toHaveAccessibleName('审阅计划');
        assert.equal(savedPlan.spec.steps[0].condition.signal.points.length,2);
        assert.equal(savedPlan.spec.entry_policy.parts,3);
        console.log('趋势线图选锚点至审阅（自动化 ms）',Math.round(performance.now()-start));
        assert.deepEqual(errors,[]);
        return;
      }
      await newRulePlan();
      await entryMode('趋势线').click();
      if(process.env.MOBILE_ROLLING){
        const trigger=editor.getByRole('button',{name:'滚动挂单',exact:true});
        await expect(trigger).toHaveAttribute('aria-pressed','true');
        await expect(editor.getByText(/当前值守版本仅支持保存草稿/)).toBeVisible();
        for (const width of [320,375,412]) {
          for (const theme of ['dark','light']) {
            await changeTheme(width,theme,16);
            assert(await editor.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
            await shot('rolling-'+width+'-'+theme);
          }
        }
        await editor.getByRole('button',{name:'收盘确认',exact:true}).click();
        await expect(trigger).toHaveAttribute('aria-pressed','false');
        await trigger.click();
        await expect(trigger).toHaveAttribute('aria-pressed','true');
        return;
      }
      await editor.getByRole('button',{name:'放大价格预览'}).click();
      await dialog().getByRole('button',{name:'编辑锚点'}).click();
      await ready();
      await expect(page.locator('.mobile-full-page:has(.trade-view)')).toHaveCount(1);
      await shot('select-a');
      await button('确认起点 A').tap();
      await expect(line.locator('.trend-marks span')).toHaveCount(2);
      await page.waitForTimeout(150);
      await shot('select-b');
      await button('起点 A').tap();
      await dialog().getByRole('button',{name:'重置',exact:true}).click();
      await page.getByRole('alertdialog').getByRole('button',{name:'重置'}).click();
      await expect(primary).toHaveText('确认起点 A');
      await button('最新').click();
      await expect(primary).toBeDisabled();
      await button('手填价格').click();
      const input=line.getByLabel('锚点价格');
      await plot.press('Home');
      await input.fill('1.102345');
      await expect(primary).toBeDisabled();
      await input.fill('1.10123');
      await expect(primary).toBeEnabled();
      await changeTheme(375,'light',14,430);
      await input.focus();
      await primary.scrollIntoViewIfNeeded();
      await expect(input).toBeInViewport();
      await shot('keyboard');
      await changeTheme(375,'dark',14);
      await button('确认起点 A').tap();
      await plot.press('Home');
      await expect(primary).toBeDisabled();
      await expect(line.locator('.trend-hint')).toContainText('须晚于');
      await button('D1').click();
      await ready();
      await expect(plot).toHaveAttribute('data-rows','4');
      await plot.press('Home');
      await button('确认起点 A').click();
      // The last daily candle lacks observation evidence. Retain both valid anchors for
      // inspection without projecting a line or allowing it to be applied.
      await expect(line.locator('.trend-hint')).toContainText('从 A 到最新收盘有未确认');
      await expect(primary).toBeDisabled();
      const markers=line.locator('.trend-marks span');
      await expect(markers.nth(0)).toBeVisible();
      await expect(markers.nth(1)).toBeVisible();
      await button('最新').tap();
      await expect(line.locator('.trend-hint')).toContainText('已收盘、来源已确认');
      await expect(markers.nth(0)).toBeVisible();
      await expect(markers.nth(1)).toBeHidden();
      await button('H4').click();
      await ready();
      await expect(primary).toHaveText('确认终点 B');
      await expect(button('起点 A')).toContainText('1.10123');
      await dialog().getByRole('button',{name:'重置',exact:true}).click();
      await page.getByRole('alertdialog').getByRole('button',{name:'重置'}).click();
      await expect(primary).toHaveText('确认起点 A');
      await expect(primary).toBeEnabled();
      const box=await canvas.boundingBox();
      const touch=await context.newCDPSession(page);
      const send=(type,...points)=>touch.send('Input.dispatchTouchEvent',{type,touchPoints:points.map(([x,y],id)=>({id,x:box.x+x,y:box.y+y}))});
      const drag=async(x,y,dx,dy)=>{
        await send('touchStart',[x,y]);
        await send('touchMove',[x+dx/2,y+dy/2]);
        await send('touchMove',[x+dx,y+dy]);
        await send('touchEnd');
      };
      const first=await pos();
      await drag(120,125,39,0);
      await expect.poll(pos).toBeGreaterThan(first);
      await drag(100,154,-39,0);
      await expect.poll(pos).toBe(first);
      await drag(box.width-10,126,0,42);
      await expect(button('自适应价格轴')).toHaveAttribute('aria-pressed','true');
      await button('自适应价格轴').tap();
      await expect(button('自适应价格轴')).toHaveAttribute('aria-pressed','false');
      await send('touchStart',[40,125],[145,125]);
      await send('touchMove',[30,125],[170,125]);
      await send('touchEnd');
      await button('平移图表').tap();
      await drag(120,124,-43,-11);
      assert.equal(await pos(),first);
      await button('恢复十字线').tap();
      const hold=await button('上一根').boundingBox();
      await page.mouse.move(hold.x+15,hold.y+15);
      await page.mouse.down();
      await page.waitForTimeout(770);
      await page.mouse.up();
      const moved=await pos();
      assert(moved<=first-2);
      await page.waitForTimeout(300);
      assert.equal(await pos(),moved);
      await button('确认起点 A').tap();
      await expect(primary).toHaveText('确认终点 B');
      await expect(line.locator('.trend-marks span[data-candidate=true]')).toBeVisible();
      for(const width of [320,375,412])for(const theme of ['dark','light'])for(const font of [14,21]){
        await changeTheme(width,theme,font);
        const name=[width,theme,font].join('-');
        await shot(name);
        if (width>=375 && font===14) {
          assert(await line.locator('.trend-ohlc button').evaluateAll(buttons=>
            buttons.every(b=>Math.abs(b.getBoundingClientRect().top-buttons[0].getBoundingClientRect().top)<1)), 'OHLC uses extra row '+name);
        }
        assert(await line.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'trend overflow '+name);
        await expect(plot).toBeInViewport({ratio:0.97});
        await expect(primary).toBeInViewport({ratio:0.97});
        assert(await line.locator('.trend-anchors strong,.trend-ohlc strong').evaluateAll(list=>list.every(
          el=>el.scrollWidth<=el.parentElement.clientWidth+1 && el.offsetHeight<parseFloat(getComputedStyle(el).fontSize)*1.8
        )),'broken price '+name);
      }
      await changeTheme(812,'light',14,375);
      await shot('landscape');
      await expect(primary).toBeInViewport({ratio:0.97});
      await changeTheme(375,'dark',14);
      trendCheckError=true;
      await button('确认终点 B').tap();
      await expect(button('刷新核对')).toBeVisible();
      await expect(apply).toBeDisabled();
      trendCheckError=false;
      await button('刷新核对').click();
      await expect(apply).toBeEnabled();
      await context.setOffline(true);
      await expect(apply).toBeDisabled();
      await expect(canvas).toBeVisible();
      await context.setOffline(false);
      await expect(apply).toBeEnabled();
      await button('终点 B').tap();
      await expect(apply).toHaveCount(0);
      await button('上一根').tap();
      trendDelay=900;
      await button('更新终点 B').tap();
      await button('D1').click();
      await ready();
      await page.waitForTimeout(1000);
      await expect(apply).toHaveCount(0);
      await expect(plot).toHaveAttribute('data-rows','4');
      trendDelay=0;
      await button('H4').tap();
      await apply.click();
      await expect(line).toHaveCount(0);
      await expect(editor.getByRole('button',{name:'编辑趋势线'})).toBeVisible();
      await pick(editor.getByRole('combobox',{name:'参考周期'}),'D1');
      await page.getByRole('alertdialog').getByRole('button',{name:'取消'}).tap();
      await expect(editor.getByRole('combobox',{name:'参考周期'})).toContainText('H4');
      await expect(editor.getByRole('button',{name:'编辑趋势线'})).toBeVisible();
      await shot('applied');
      await newRulePlan();
      await editor.getByLabel('挂单目标价').fill('1.09800');
      await editor.getByLabel('初始止损（必填）').fill('1.10800');
      for(const module of ['protection','add']){
        await moduleTrigger(module).tap();
        if(module==='protection'){
          await editor.getByRole('button',{name:'添加保护规则'}).click();
          await pick(editor.getByRole('combobox',{name:'保护类型'}),'趋势线保护');
        } else {
          await editor.getByLabel('同向加仓一次').check();
          await pick(editor.getByRole('combobox',{name:'加仓条件'}),'趋势线收盘穿越');
          await editor.getByLabel('加仓手数').fill('0.02');
        }
        await editor.getByRole('button',{name:'设置趋势线'}).tap();
        await ready();
        await expect(button('H1')).toHaveCount(0);
        await button('确认起点 A').tap();
        await button('确认终点 B').tap();
        await expect(line.locator('.trend-review')).toContainText(module==='add'?'须已保本':'收紧');
        await apply.tap();
        await expect(line).toHaveCount(0);
        await expect(editor.getByRole('button',{name:'编辑趋势线'})).toBeVisible();
        if(module==='add')await expect(editor.getByLabel('加仓手数')).toHaveValue('0.02');
      }
      await moduleTrigger('protection').click();
      await expect(editor.getByRole('button',{name:'编辑趋势线'})).toBeVisible();
      assert.deepEqual([...new Set(requests.filter(r=>r.path.endsWith('/trend-preview')).map(r=>r.body.module))],['entry','protection','add']);
      assert(!requests.some(r=>r.path==='/api/trading/plans'&&r.method==='POST'||r.path.includes('/commands')));
      assert.deepEqual(errors,[]);
      console.log('Trend gestures, layout, stale responses, conflict, offline, frame drafts and module isolation passed');
      return;
    }
    if(process.env.MOBILE_CAPTURE_GUARD){
      account.candle_stop_v1=true;
      for(const mode of ['指定价格','趋势线','回撤捕捉']){
        await newRulePlan();
        if(mode!=='指定价格')await entryMode(mode).click();
        const panel=editor.locator('.capture-offset');
        const frame=editor.getByRole('combobox',{name:'回撤周期'});
        const period=panel.getByLabel('ATR 周期',{exact:true});
        const multiple=panel.getByRole('textbox',{name:/^ATR[0-9]+ 倍数$/});
        if(mode==='回撤捕捉'){
          await expect(period).toHaveValue('14');
          await expect(multiple).toHaveValue('0.3');
          await expect(panel).toContainText('1.09540');
          await period.fill('7');
          await expect.poll(()=>requests.some(r=>r.path.endsWith('/entry-offset')&&r.body.period===7)).toBe(true);
          await period.fill('20');
          await multiple.fill('0.5');
          await expect(panel).toContainText('1.09500');
          await page.waitForTimeout(1050);
          await expect(panel).toContainText('1.09500');
          await panel.getByRole('switch',{name:'ATR 偏移'}).click();
          await expect(panel).toContainText('无偏移');
          await expect(panel.locator('.entry-calculation strong')).toHaveText('1.09600');
          await panel.getByRole('switch',{name:'ATR 偏移'}).click();
          await expect(period).toHaveValue('20');
          await expect(multiple).toHaveValue('0.5');
          await expect(editor.getByLabel('止损 ATR 周期',{exact:true})).toHaveValue('14');
          await editor.getByText('收盘确认',{exact:true}).click();
          await expect(panel).toContainText('确认门槛');
          await pick(frame,'M1');
          await expect(period).toBeDisabled();
          await expect(period).toHaveValue('20');
          await expect(panel.getByRole('button',{name:'使用 ATR14'})).toBeVisible();
          await pick(frame,'H1');
          await expect(period).toHaveValue('20');
          await expect(panel).toContainText('1.09500');
          await saveDraft().click();
          await expect(editor).toContainText('草稿已保存');
          assert.equal(savedPlan.spec.entry_draft_v1.capturePeriod, '20');
          assert.equal(savedPlan.spec.entry_draft_v1.captureMultiple, '0.5');
          assert.equal(savedPlan.spec.entry_draft_v1.captureOffset, true);
          assert.equal(savedPlan.spec.entry_draft_v1.atrPeriod, '14');
          await panel.scrollIntoViewIfNeeded();
          await shot('capture');
        }
        await moduleTrigger('protection').click();
        const preset=editor.locator('.fill-preset');
        const guard=editor.getByLabel('成交后第几次收盘');
        await expect(preset).toContainText(mode==='回撤捕捉'?'H1':'H4');
        await preset.click();
        await expect(guard).toHaveValue('1');
        await expect(preset).toHaveCount(0);
        await editor.getByRole('button',{name:'删除规则 1'}).click();
        await expect(guard).toHaveCount(0);
        await preset.click();
        await expect(guard).toHaveValue('1');
        if(mode!=='回撤捕捉') continue;
        await guard.clear();
        await expect(editor.getByRole('combobox',{name:'确认 K 线周期'})).toHaveCount(1);
        await expect(editor.getByRole('combobox',{name:'启动条件'})).toHaveCount(0);
        await guard.fill('2');
        await expect(moduleTrigger('protection')).toContainText('K 线一次保护');
        await guard.fill('1');
        await shot('guard');
        await moduleTrigger('entry').click();
        await pick(frame,'H4');
        await expect(period).toHaveValue('20');
        await expect(editor.getByLabel('止损 ATR 周期',{exact:true})).toHaveValue('14');
        await reviewPlan().click();
        await expect(editor).toHaveAccessibleName('审阅计划');
        await expect(editor).toContainText('30 分钟');
        await shot('review');
        const [entry,protection]=savedPlan.spec.steps;
        assert.equal(savedPlan.spec.steps.length,2);
        const c=entry.condition.capture;
        assert.equal(c.protect_fill,false);
        assert.equal(c.trigger,'close');
        assert.deepEqual(c.entry_offset_v1,{enabled:true,period:20,multiplier:'0.5'});
        assert.equal(entry.initial_stop_v1.atr_period,14);
        assert.equal(c.timeframe,'H4');
        assert.equal(protection.condition.managed_exit.candle.timeframe,'H1');
        assert.deepEqual(protection.condition.managed_exit.protection,
          {mode:'candle',start:'immediate',once_at:1,offset:0,atr:'0.3'});
      }
      // Projection of an unbound guard must not use the price/partial exit template.
      savedPlan={spec:{title:'成交后保护',schema_version:2,steps:[],expires_at:null,
        max_account_risk_usd:'50', management_rules:{hours:720,symbol:'EURUSD',side:'sell',rules:[{
          action:'trail',managed_kind:'protection_v1',percent:'',managed_exit:{
            candle:{...account.exit_sources.EURUSD,timeframe:'H1'},
            protection:{mode:'candle',start:'immediate',offset:0,atr:'0.3',once_at:1}}}]}}};
      account.plans=[savedPlanBody()];
      await page.reload();
      await plansTab.tap();
      await page.getByRole('button',{name:/待加入持仓/}).click();
      await expect(page.getByText('H1 · 成交柱保护 · 收盘只收紧一次 · 0.3 × ATR14',{exact:true}).first()).toBeVisible();
      await expect(page.locator('body')).not.toContainText(/undefined|平原仓 %/);
      await shot('unbound');
      await page.getByRole('button', {name:'返回',exact:true}).click();
      await expect(plansTab).toBeVisible();
      await newRulePlan(true);
      await entryMode('回撤捕捉').click();
      const offsetPanel=editor.locator('.capture-offset');
      const threshold=offsetPanel.locator('.entry-calculation strong');
      await expect(threshold).toHaveText('1.09540');
      await offsetPanel.getByRole('switch',{name:'ATR 偏移'}).click();
      await expect(threshold).toHaveText('1.09600');
      const frame=editor.getByRole('combobox',{name:'回撤周期'});
      for (const [tf, last, hint] of [
        ['H1',{low:'1.096001'},'参考价不符合合约精度'],
        ['H4',{session_conflict:true},'等待有效参考柱'],
        ['H1',{complete:false},'等待有效参考柱'],
      ]) {
        captureLastBar=last;
        await pick(frame,tf);
        await expect(offsetPanel).toContainText(hint);
        await expect(threshold).toHaveText('—');
        await expect(editor.locator('.entry-metrics')).not.toContainText('0.01 手');
      }
      captureLastBar={complete:false,time_closed:true,observed_minutes:45};
      await pick(frame,"H4");
      await expect(offsetPanel).toContainText("45 根 M1");
      await expect(threshold).toHaveText("1.09600");
      await pick(frame,"H1");
      captureLastBar={};
      await pick(frame,'H4');
      await expect(threshold).toHaveText('1.09600');
      await offsetPanel.getByRole('switch',{name:'ATR 偏移'}).click();
      await offsetPanel.getByLabel('ATR 周期',{exact:true}).fill('20');
      await pick(symbolPicker,'BTCUSD');
      await expect(offsetPanel.locator('.entry-calculation strong')).toHaveText('—');
      await offsetPanel.getByRole('button',{name:'使用原规则 0.3 × ATR14'}).click();
      await expect(offsetPanel.getByLabel('ATR 周期',{exact:true})).toHaveValue('14');
      await expect(offsetPanel.getByRole('switch',{name:'ATR 偏移'})).toBeDisabled();
      await expect(offsetPanel.getByRole('button',{name:'使用原规则 0.3 × ATR14'})).toHaveCount(0);
      assert.deepEqual(errors,[]);
      console.log('Capture buffer isolation, race, independent guard for three entry types and review passed');
      return;
    }
    if (process.env.MOBILE_PROTECTION_ONLY === '1') {
      account.exit_sources = {EURUSD:{composite_id:'exit-fixture',revision_id:'confirmed-v1',calendar:'ny17'}};
      account.stop_indicators = {EURUSD:['H4:protection:close']};
      const out=process.env.MOBILE_TRADING_OUTPUT;
      if(out)fs.mkdirSync(out,{recursive:true});
      for(const width of [320,375,412]){
        for(const scheme of ['light','dark'])for(const font of [14,21]){
          await page.setViewportSize({width,height:812});
          await page.emulateMedia({colorScheme:scheme});
          account.plans=[];
          await page.goto(`http://127.0.0.1:${server.address().port}/m/trading`);
          await plansTab.tap();
          await createPlan.tap();
          await dialog().getByRole('button',{name:/^新建计划/}).click();
          await pick(symbolPicker,'EURUSD');
          await selectSide('做空');
          await moduleTrigger('protection').click();
          await editor.getByRole('button',{name:'添加保护规则'}).click();
          const action=editor.getByRole('combobox',{name:'执行动作'}).last();
          await pick(action,'锁定盈利 R');
          await editor.getByLabel('触发 R',{exact:true}).fill('2');
          await expect(editor.getByLabel('锁定盈利 R',{exact:true})).toHaveValue('0.5');
          await editor.getByRole('button',{name:'添加保护规则'}).click();
          const category=editor.getByRole('combobox',{name:'保护类型'}).last();
          await pick(category,'K 线保护');
          await pick(editor.getByRole('combobox',{name:'确认 K 线周期'}),'D1');
          await editor.getByRole('switch',{name:'ATR 缓冲'}).click();
          await expect(editor.getByRole('group',{name:'保护 ATR 参数'}).getByLabel('ATR 倍数',{exact:true})).toHaveValue('0.3');
          await page.evaluate(({theme,font})=>{
            document.querySelector('.mobile-app').dataset.theme=theme;
            document.documentElement.style.fontSize=font+'px';
          },{theme:scheme,font});
          assert(await editor.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
          if(out) await page.screenshot({path:path.join(out,`stop-${width}-${scheme}-${font}.png`),animations:'disabled'});
          await editor.getByRole('button',{name:'添加保护规则'}).click();
          await pick(category,'趋势线保护');
          await pick(editor.getByRole('combobox',{name:'确认方式'}),'收盘穿越后回踩');
          await editor.getByRole('button',{name:'设置趋势线'}).click();
          await expect(dialog().locator('.trend-editor [data-ready="true"]')).toBeVisible({timeout:15000});
          await back();
          await expect(editor.getByLabel('等待回踩根数')).toHaveValue('3');
          await pick(action,'平 1 份');
          await expect(editor.getByLabel('等待回踩根数')).toHaveValue('3');
          await expect(editor.getByRole('combobox',{name:'共分几份'})).toHaveText(/分 3 份/);
        }
      }
      assert.deepEqual(errors,[]);
      console.log('protection editor light/dark 320,375,412 and back passed');
      return;
    }
    if (process.env.MOBILE_REOPEN_ENTRY_ONLY === '1') {
      freshHoldings=true;
      const source={composite_id:'exit-fixture',revision_id:'test',calendar:'ny17'};
      account.exit_sources={EURUSD:source};
      const points=[1,2].map(i=>({start:now-(4-i)*14400000,field:'low',price:'1.09900'}));
      const countdown=process.env.MOBILE_COUNTDOWN_ONLY==='1';
      if(countdown) await page.clock.install({time:now});
      const entry_deadline=now+(countdown?120000:86400000);
      savedPlan={spec:{title:'折返测试',schema_version:2,entry_deadline,expires_at:now+604800000,
        max_account_risk_usd:'50',template_source:{template_id:'test',version:1},steps:[{
          id:'entry',module:'entry',intent:{action:'open',symbol:'EURUSD',rule_version:'v1',order_type:'sell',
            sl:'1.10700',price:'1.09900',lots:'0.03',max_loss_usd:'10',max_spread:'0.00030',max_deviation:'0.00020',
            sizing:'risk_budget_usd_v1'},condition:{kind:'price_signal',source:'price_signal_v1',
              signal:{...source,basis:'trend',points,timeframe:'H4',direction:'below',window_minutes:5,max_chase_atr:'0.3'}}
        }]}};
      const split=process.env.MOBILE_PROTECTION_REOPEN;
      const capture=split==='capture';
      const protectionPoints=points.map((p,i)=>({...p,start:now-(4-i)*86400000,field:'high',price:'1.10700'}));
      if(capture){
        const first=savedPlan.spec.steps[0];
        first.intent={...first.intent,order_type:'sell_stop',entry_policy:'candle_capture_v2'};
        delete first.intent.price;
        delete first.intent.sl;
        first.condition={kind:'candle_capture',source:'candle_capture_v1',capture:{...source,timeframe:'H4',
          max_chase_atr:'0.3',trigger:'intrabar',protect_fill:true}};
        account.capture_sources=account.exit_sources;
      }
      if(split){
        savedPlan.spec.steps.push({id:'protect',module:'protection',
          condition:{kind:'protection_v1',source:'managed_exit_v1',managed_exit:{candle:{...source,timeframe:'D1'},
            protection:{mode:'candle',start:'immediate',offset:2,atr:'0.3'}}},
          intent:{action:'modify',position_step:'entry',symbol:'EURUSD',rule_version:'v1',sl_policy:'confirmed_trail_v1'}},
          {id:'reduce',module:'exit',condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'2'},
          ...(split!=='third'?{portions:3,targets:['entry'],trigger:'entry',exit_scope:'selected_positions'}:{}),
          intent:{action:'close',position_step:'entry',symbol:'EURUSD',rule_version:'v1',
            ...(split==='third'?{original_fraction:'1/3'}:{})}});
      }
      if(split==='lines'){
        savedPlan.spec.steps[1].condition={kind:'boundary_v1',source:'managed_exit_v1',managed_exit:{
          candle:{...source,timeframe:'D1'},points:protectionPoints,
          boundary:{basis:'trend',direction:'above',confirmation:'close',stop:'entry'}}};
      }
      account.plans=[savedPlanBody()];
      await page.reload();
      await plansTab.tap();
      await page.getByRole('button',{name:/待批准/}).click();
      if (process.env.MOBILE_START_RECOVERY) {
        const activate=page.getByRole('button',{name:'批准并启动值守',exact:true});
        await activate.click();
        await expect(page.getByText(/启动结果待核对/).first()).toBeVisible();
        await page.reload();
        await activate.click();
        await expect(activate).toHaveCount(0);
        const starts=requests.filter(r=>r.path.endsWith('/approve-and-start'));
        const checks=requests.filter(r=>r.path.endsWith('/requests/lookup'));
        assert.equal(starts.length,1);
        assert.equal(checks.length,1);
        assert.deepEqual(checks[0].body,starts[0].body);
        console.log('Lost activation response and reload recovered by original key');
        return;
      }
      await expect(page.getByRole('button',{name:'批准计划',exact:true})).toBeEnabled();
      if(process.env.MOBILE_ALLOCATION_ONLY){
        const summary=page.getByLabel('分批退出汇总');
        await expect(summary).toContainText('基准 0.70 · 已平 0.23 · 剩余 0.47');
        await summary.locator('summary').click();
        await expect(summary.getByText('各份手数 · 0.13 / 0.13 / 0.14')).toBeVisible();
        for(const width of [320,375,412]){
          await page.setViewportSize({width,height:812});
          await page.evaluate(()=>{document.documentElement.style.fontSize='21px';});
          assert(await summary.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
        }
        await back();
        await expect(summary).toHaveCount(0);
        assert.deepEqual(errors,[]);
        console.log('allocation totals, individual rounding, large font and back passed');
        return;
      }
      if (countdown) {
        await expect(page.getByText('剩余 2 分钟',{exact:false})).toBeVisible();
        await page.clock.fastForward(65000);
        await expect(page.getByText(/剩余 \d+ 秒/)).toBeVisible();
        await page.clock.fastForward(60000);
        await expect(page.getByRole('button',{name:'批准计划',exact:true})).toHaveCount(0);
        assert(!requests.some(r=>r.path==='/api/trading/approve-entry'));
        console.log('entry countdown minute, second and expiry passed');
        return;
      }
      await expect(page.getByText('剩余 24 小时',{exact:false})).toBeVisible();
      if(split==='shared'){
        await page.getByText(/同轮最多 2 条平仓指令/).click();
        await expect(page.getByText(/前序最多 1 条/)).toBeVisible();
      }
      await page.getByText('执行细节',{exact:true}).first().click();
      await expect(page.getByText('最大点差 / 偏离').first()).toBeVisible();
      await page.getByRole('button',{name:'编辑草稿'}).click();
      if(capture){
        await editor.getByText('执行限制',{exact:true}).click();
        await editor.getByLabel('最大追入距离（ATR 倍数）').fill('0.2');
      }
      else {
        await expect(editor.getByRole('button',{name:'编辑趋势线',exact:true}).first()).toBeVisible();
        await editor.getByLabel('初始止损（必填）').fill('1.10800');
      }
      await saveDraft().click();
      await expect(editor.getByRole('status')).toContainText('草稿已保存');
      assert.equal(savedPlan.spec.entry_deadline,entry_deadline);
      if(capture){
        assert.equal(savedPlan.spec.steps[0].condition.capture.timeframe,'H4');
        assert.equal(savedPlan.spec.steps[0].condition.capture.protect_fill,true);
        await moduleTrigger('protection').click();
        await expect(editor.getByText(/原成交柱保护 · H4/)).toBeVisible();
        await editor.getByRole('button',{name:'转为独立保护'}).click();
        const notice=page.getByRole('alertdialog');
        await expect(notice).toContainText('30 分钟');
        await notice.getByRole('button',{name:'转换规则'}).click();
        await expect(editor.getByLabel('成交后第几次收盘')).toHaveValue('1');
        await saveDraft().click();
        await expect.poll(()=>savedPlan.spec.steps[0].condition.capture.protect_fill).toBe(false);
        assert.equal(savedPlan.spec.steps.filter(step=>step.condition.managed_exit?.protection?.once_at===1).length,1);
        assert.equal(savedPlan.spec.steps.find(step=>step.condition.managed_exit?.protection?.once_at===1)
          .condition.managed_exit.candle.timeframe,'H4');
      } else {
        assert.deepEqual(savedPlan.spec.steps[0].condition.signal.points,points);
        assert.equal(savedPlan.spec.steps[0].intent.sl,'1.10800');
      }
      if(split){
        const protection=savedPlan.spec.steps.find(s=>s.module==='protection');
        const exit=savedPlan.spec.steps.find(s=>s.module==='exit');
        assert.equal(protection.condition.managed_exit.candle.timeframe,'D1');
        if(split==='lines')assert.deepEqual(protection.condition.managed_exit.points,protectionPoints);
        else assert.equal(protection.condition.managed_exit.protection.offset,2);
        assert.equal(exit.portions,split!=='third'?3:undefined);
        assert.equal(exit.intent.original_fraction,split==='third'?'1/3':undefined);
      }
      const write=requests.filter(r=>r.path==='/api/trading/plans' && r.method==='POST').at(-1);
      assert.equal(write.body.plan_id,'plan-entry');
      assert.equal(write.body.expected_version,1);
      assert(!requests.some(r=>r.path==='/api/trading/approve-entry'));
      console.log('reopened trend template draft review, edit and version passed');
      return;
    }
    if (process.env.MOBILE_SPLIT_ENTRY_ONLY === '1') {
      await plansTab.tap();
      await createPlan.tap();
      await dialog().getByRole('button', {name:/^新建计划/}).click();
      await pick(symbolPicker, 'EURUSD');
      await selectSide('做多');
      await moduleTrigger('entry').click();
      await editor.getByLabel('挂单目标价', {exact:true}).fill('1.09900');
      await editor.getByLabel('初始止损（必填）').fill('1.09800');
      await editor.getByRole('button',{name:'止盈',exact:true}).click();
      await editor.getByLabel('止盈（选填）').fill('1.10500');
      await editor.getByLabel('手数上限', {exact:true}).fill('0.05');
      await expect(editor.getByText(/止盈手数|市价拆票/)).toHaveCount(0);
      await reviewPlan().click();
      await expect(editor).toHaveAccessibleName('审阅计划');
      assert.equal(savedPlan.spec.steps.length, 1);
      assert.equal(savedPlan.spec.steps[0].intent.tp, '1.10500');
      assert.equal(savedPlan.spec.steps[0].intent.lots, '0.05');
      await editor.getByRole('button', {name:'批准计划',exact:true}).click();
      await expect(editor.getByRole('button', {name:'启动值守'})).toBeVisible();
      assert(!requests.some(r => r.path === '/api/trading/control' || r.path === '/api/trading/commands'));
      await editor.getByRole('button', {name:'启动值守'}).click();
      await expect(editor.getByRole('status')).toContainText('已启动');
      assert.equal(requests.filter(r => r.path === '/api/trading/control').length, 1);
      assert.deepEqual(errors, []);
      console.log('single entry mobile review, approval and explicit supervision passed');
      return;
    }
    if (process.env.MOBILE_CANDLE_ONLY) {
      account.candle_stop_v1=account.entry_editor_v1=true;
      account.exit_sources={EURUSD:{composite_id:'exit-fixture',revision_id:'approved-source',calendar:'ny17'}};
      await page.reload();
      await plansTab.tap();
      await createPlan.tap();
      await dialog().getByRole('button',{name:/^新建计划/}).click();
      await selectSide('做空');
      await moduleTrigger('entry').click();
      await editor.getByLabel('挂单目标价').fill('1.09800');
      await editor.getByLabel('初始止损（必填）').fill('1.10900');
      await editor.getByText('K 线止损',{exact:true}).click();
      await editor.getByLabel('2 前两根',{exact:true}).click();
      await editor.getByLabel('止损 ATR 周期',{exact:true}).fill('20');
      const stopPanel=editor.getByRole('group',{name:'止损 ATR 参数'});
      const offsetPanel=editor.getByRole('group',{name:'入场 ATR 参数'});
      await editor.getByRole('button',{name:'ATR 偏移'}).click();
      await offsetPanel.getByRole('button',{name:'入场常用周期'}).click();
      await offsetPanel.getByRole('button',{name:'7',exact:true}).click();
      await offsetPanel.getByRole('button',{name:'入场常用倍数'}).click();
      await offsetPanel.getByRole('button',{name:'0.5',exact:true}).click();
      await expect(editor.locator('.entry-offset strong')).toHaveText('1.09700');
      await expect(stopPanel.getByLabel('止损 ATR 周期',{exact:true})).toHaveValue('20');
      await expect(stopPanel.getByLabel('止损 ATR 倍数',{exact:true})).toHaveValue('0.3');
      const plot = await editor.locator('.entry-plot').elementHandle();
      const chartRoute = '**/composites/exit-fixture/chart?*';
      let blocked;
      await page.route(chartRoute,route=>{blocked=route},{times:1});
      quote.bid='1.09987';
      quote.observed_at=account.observed_at=account.snapshot.captured_at=Date.now();
      await page.evaluate(()=>document.dispatchEvent(new Event('visibilitychange')));
      await expect.poll(()=>!!blocked).toBe(true);
      await expect(editor.locator('.entry-chart-meta')).toContainText('Bid 1.09987');
      await expect(editor.locator('.entry-plot')).toBeVisible();
      assert(await plot.evaluate(el=>el.isConnected));
      await blocked.fulfill({status:500,json:{}});
      await expect(editor.locator('.entry-chart')).toContainText('上次行情');
      assert(await plot.evaluate(el=>el.isConnected));
      await editor.getByRole('button',{name:'重新读取 K 线'}).click();
      await expect(editor.locator('.entry-chart')).toContainText('自建');
      assert(await plot.evaluate(el=>el.isConnected));
      const frame=editor.getByRole('combobox',{name:'参考周期',exact:true});
      await pick(frame,'M1');
      assert(!(await plot.evaluate(el=>el.isConnected)), 'a different frame must discard the H4 preview');
      await expect(offsetPanel.locator('input').first()).toBeDisabled();
      await expect(editor.getByRole('button',{name:'使用 ATR14'})).toBeVisible();
      await pick(frame,'H4');
      await expect(offsetPanel.locator('input').first()).toHaveValue('7');
      await expect(editor.locator('.entry-offset strong')).toHaveText('1.09700');
      await expect(editor.locator('.entry-calculation[data-stop] strong')).toHaveText('1.10700');
      if(process.env.MOBILE_TRADING_OUTPUT){
        const out=process.env.MOBILE_TRADING_OUTPUT;
        for(const [width,scheme] of [[375,'light'],[412,'dark']]){
          await page.setViewportSize({width,height:840});
          await page.evaluate(theme=>document.querySelector('.mobile-app').dataset.theme=theme,scheme);
          await editor.locator('.entry-offset').evaluate(n=>n.scrollIntoView({block:'center'}));
          await page.screenshot({path:path.join(out,'both-'+scheme+'.png'),animations:'disabled'});
        }
        await stopPanel.getByRole('button',{name:'止损常用倍数'}).click();
        await stopPanel.evaluate(n=>n.scrollIntoView({block:'center'}));
        await page.screenshot({path:path.join(out,'quick.png'),animations:'disabled'});
        await stopPanel.getByRole('button',{name:'0.3',exact:true}).click();
      }
      await editor.getByRole('button',{name:'ATR 偏移'}).click();
      await expect(editor).toContainText('1.10700');
      await expect(editor.locator('.entry-metrics')).toContainText('9.08 USD');
      await editor.getByText('执行限制',{exact:true}).click();
      const units=editor.getByRole('combobox',{name:'止损距离单位'});
      await pick(units,'pip');
      await editor.locator('#plan-min-stop').fill('12.5');
      await pick(units,'价差');
      await expect(editor.locator('#plan-min-stop')).toHaveValue('0.00125');
      await editor.getByText('执行限制',{exact:true}).click();
      await editor.getByRole('button',{name:'放大价格预览'}).click();
      // A mismatching root must not be plotted at the offset stop price.
      await expect(page.locator('.trade-view [data-markers="0"]')).toBeVisible();
      await page.locator('.entry-levels').getByRole('button',{name:/止损/}).click();
      await expect(page.locator('.trade-view')).toHaveAttribute('data-locked','false');
      await expect(page.locator('.trade-view')).toContainText('止损参考柱与当前行情不一致');
      await page.getByRole('button',{name:'十字线',exact:true}).click();
      await page.screenshot({path:'/tmp/cst-chart.png'});
      await back();
      await expect(page.locator('.trade-view')).toHaveCount(0);
      const ruleChart=page.locator('.entry-view');
      const openRuleChart=async()=>{
        await editor.getByRole('button',{name:'放大价格预览'}).click();
        await expect(ruleChart.locator('.trade-canvas')).toHaveAttribute('data-ready','true');
        await ruleChart.locator('.entry-levels').getByRole('button',{name:/止损/}).click();
        await expect(ruleChart).toHaveAttribute('data-locked','true');
        await expect(ruleChart.getByRole('button',{name:'设为止损'})).toHaveCount(0);
      };
      const stopApi='**/api/trading/entry-stop';
      const rootBar={open:'1.09900',high:'1.10500',low:'1.09600',close:'1.10200',sl:'1.10705'};
      const boundary=Math.floor(now/14400000)*14400000;
      await page.route(stopApi,r=>r.fulfill({json:{...rootBar,start:boundary,end:boundary+14400000}}));
      await editor.getByLabel('0 当前',{exact:true}).click();
      await expect(editor.locator('.entry-calculation[data-stop] strong')).toHaveText('1.10705');
      const thumbnail = editor.locator('.entry-plot');
      await expect(thumbnail.locator('[data-reference]')).toHaveCount(1);
      assert(await thumbnail.evaluate(plot => {
        const wick = plot.querySelector('[data-reference] line');
        const marker = plot.querySelector('[data-level="止损"] circle');
        return marker && marker.cx.baseVal.value === wick.x1.baseVal.value &&
          marker.cy.baseVal.value < wick.y1.baseVal.value;
      }), 'Sell stop must sit above the high of the illustrated forming bar');
      await openRuleChart();
      await expect(ruleChart).toContainText('参考柱 · 仅供查看');
      await expect(ruleChart.locator('.trade-actions button').first()).toBeDisabled();
      await back();await expect(ruleChart).toHaveCount(0);
      await page.unroute(stopApi);
      await page.route(stopApi,r=>r.fulfill({json:{...rootBar,sl:'1.10706',start:Date.parse('2026-03-10T21:00Z'),end:Date.parse('2026-03-11T21:00Z')}}));
      const stopFrame=editor.getByRole('combobox',{name:'止损周期',exact:true});
      await editor.getByLabel('1 上一根',{exact:true}).click();
      await pick(stopFrame,'D1');
      await expect(editor.locator('.entry-calculation[data-stop] strong')).toHaveText('1.10706');
      await openRuleChart();
      await expect(ruleChart.locator('[data-view-frame="D1"]')).toBeVisible();
      await expect(ruleChart.locator('output')).toContainText('1.10500');
      await expect(ruleChart.locator('output')).toContainText('止损偏移 20.6 pip');
      await expect(ruleChart.locator('[data-markers="1"]')).toBeVisible();
      await back();await expect(ruleChart).toHaveCount(0);
      await page.unroute(stopApi);
      await pick(stopFrame,'H4');
      await editor.getByLabel('2 前两根',{exact:true}).click();
      await expect(editor.locator('.entry-calculation[data-stop] strong')).toHaveText('1.10700');
      for(const width of [375,412])for(const scheme of ['light','dark'])for(const size of [100,150]){
        await page.setViewportSize({width,height:750});
        await page.emulateMedia({colorScheme:scheme});
        await page.evaluate(({scheme,size})=>{
          document.querySelector('.mobile-app').dataset.theme=scheme;
          document.documentElement.style.fontSize=(size*0.14)+'px';
        },{scheme,size});
        await editor.getByLabel('止损 ATR 周期',{exact:true}).evaluate(n=>n.scrollIntoView({block:'center'}));
        await page.screenshot({animations:'disabled',path:'/tmp/cst-'+width+'-'+scheme+'-'+size+'.png'});
        assert(await editor.locator(".plan-entry-scroll").evaluate(el=>el.scrollWidth<=el.clientWidth+1));
      }
      await editor.getByText('指定止损价',{exact:true}).click();
      await expect(editor.getByLabel('初始止损（必填）')).toHaveValue('1.10900');
      await editor.getByLabel('初始止损（必填）').fill('');
      await editor.getByText('K 线止损',{exact:true}).click();
      await reviewPlan().click();
      await expect.poll(()=>savedPlan?.spec?.steps?.length).toBeGreaterThan(0);
      assert.equal(savedPlan.spec.steps[0].initial_stop_v1.minimum_distance,'0.00125');
      assert.equal(savedPlan.spec.steps[0].initial_stop_v1.shift,2);
      assert.equal(savedPlan.spec.steps[0].initial_stop_v1.atr_period,20);
      assert(!savedPlan.spec.steps[0].intent.sl);
      console.log('candle stop editor passed');
      return;
    }
    if (process.env.MOBILE_OPENING_ONLY) {
      account.entry_editor_v1=account.opening_editor_v2=true;
      if(process.env.MOBILE_DYNAMIC_OPEN){
        account.candle_stop_v1=true;
        account.exit_sources={EURUSD:{composite_id:'exit-fixture',revision_id:'approved-source',calendar:'ny17'}};
      }
      quote.observed_at=now-86400000;
      await page.reload();
      await plansTab.tap();
      await createPlan.tap();
      await dialog().getByRole('button',{name:/^新建计划/}).click();
      await selectSide('做空');
      await moduleTrigger('entry').click();
      await expect(editor).toContainText('MT4 休市参考');
      await editor.getByLabel('挂单目标价').fill('1.06700');
      await editor.getByLabel('初始止损（必填）').fill('1.07200');
      await expect(editor).toContainText('Sell Stop');
      if(process.env.MOBILE_DYNAMIC_OPEN){
        await editor.getByText('K 线止损',{exact:true}).click();
        await editor.getByLabel('1 上一根',{exact:true}).click();
      }
      await reviewPlan().click();
      const area=editor.locator('.opening-review');
      await expect(area).toContainText('仅按原价');
      await expect(area).toContainText('首次恢复交易起最多 5 分钟');
      assert.equal(savedPlan.spec.opening_policy_v3.clock,'first_recovery_v1');
      assert.equal(savedPlan.spec.opening_policy_v3.window,undefined);
      assert.equal(savedPlan.spec.opening_policy_v3.choice.strategy,'original_only');
      await area.locator('summary').click();
      await area.getByLabel('最晚派发时间',{exact:true}).fill('2036-12-28T12:00');
      await area.locator('summary').click();
      await pick(area.getByRole('combobox',{name:'开市执行策略'}),'允许追入');
      await pick(area.getByRole('combobox',{name:'超出追入范围'}),'超出范围等待回踩');
      await expect(area.getByLabel('最大接受跳空')).toHaveValue('0.5');
      await expect(editor.getByRole('button',{name:/批准/})).toHaveCount(0);
      await editor.getByRole('button',{name:'重新核验开市策略'}).click();
      await expect(area).toContainText('回踩挂 Sell Limit 1.06600');
      if(process.env.MOBILE_DYNAMIC_OPEN){
        await expect(area).toContainText('1R 价差 0.04000');
        await expect(area).toContainText('追入上限 0.00100');
        await expect(area).toContainText('历史样本仅供试算');
        await expect(area).toContainText('40.08 USD');
        console.log('dynamic opening review passed');
        return;
      }
      assert.equal(savedPlan.spec.opening_policy_v3.choice.overflow,'retest');
      assert(savedPlan.spec.opening_policy_v3.choice.dispatch_until>now);
      const out=process.env.MOBILE_TRADING_OUTPUT;
      for(const width of [375,412]) for(const theme of ['light','dark']) for(const size of [14,21]){
        await page.setViewportSize({width,height:width===375?710:840});
        await page.evaluate(([theme,size])=>{
          document.documentElement.style.fontSize=size+'px';
          document.querySelector('.mobile-app').dataset.theme=theme;
        },[theme,size]);
        await area.evaluate(e=>e.scrollIntoView({block:'start'}));
        await page.waitForTimeout(450);
        assert(await area.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
        if(out)await page.screenshot({path:path.join(out,width+'-'+theme+'-'+size+'.png')});
      }
      assert(!requests.some(r=>r.path.includes('approve-entry')));
      assert.deepEqual(errors,[]);
      await editor.getByRole("button",{name:"批准并启动值守"}).click();
      await expect.poll(()=>requests.filter(r=>r.path.endsWith("/approve-and-start")).length).toBe(1);
      await expect.poll(()=>savedPlan.state).toBe("active");
      assert.equal(savedPlan.spec.opening_policy_v3.choice.overflow,"retest");
      assert.deepEqual(errors,[]);
      console.log('Opening policy re-review, eight layouts and approval/start passed');
      return;
    }
    if (process.env.MOBILE_ALL_HOURS) {
      account.entry_editor_v1=true;
      account.blockers=['BRIDGE_OFFLINE','SNAPSHOT_STALE'];
      quote.observed_at=account.observed_at=now-86400000;
      account.exit_sources={EURUSD:{composite_id:'exit-fixture',revision_id:'r1',calendar:'ny17'}};
      await page.reload();
      await plansTab.tap();
      await createPlan.tap();
      await dialog().getByRole('button',{name:/^新建计划/}).click();
      await selectSide('做空');
      await moduleTrigger('entry').click();
      await editor.getByLabel('挂单目标价').fill('1.07300');
      await reviewPlan().click();
      await expect(editor).toContainText('请填写初始止损');
      await expect(editor.getByRole('button',{name:/批准/})).toHaveCount(0);
      assert.equal(savedPlan.spec.steps.length,0);
      await editor.getByRole('button',{name:'返回修改'}).last().click();
      await editor.getByLabel('挂单目标价').fill('1.07300');
      await editor.getByLabel('初始止损（必填）').fill('1.07600');
      const metrics=editor.locator('.entry-metrics');
      await expect(metrics).toContainText('0.03 手');
      await expect(metrics).toContainText('9.00 USD');
      await expect(editor).toContainText('按单笔预算试算');
      await expect(editor).toContainText('7 天入场');
      await editor.getByRole('button',{name:'ATR 偏移'}).click();
      await editor.getByLabel('ATR 周期',{exact:true}).fill('20');
      await expect(editor).toContainText('1.07240');
      const out=process.env.MOBILE_TRADING_OUTPUT;
      for(const width of [375,412])for(const theme of ['light','dark'])for(const size of [14,21]){
        await page.setViewportSize({width,height:width===375?710:840});
        await page.evaluate(([theme,size])=>{
          document.documentElement.style.fontSize=size+'px';
          document.querySelector('.mobile-app').dataset.theme=theme;
        },[theme,size]);
        await editor.getByLabel('ATR 周期',{exact:true}).scrollIntoViewIfNeeded();
        await page.waitForTimeout(180);
        assert(await editor.evaluate(e=>e.scrollWidth<=e.clientWidth+1));
        if(out)await page.screenshot({path:path.join(out,width+'-'+theme+'-'+size+'.png')});
      }
      await saveDraft().click();
      await expect(editor).toContainText('草稿已保存');
      assert.equal(savedPlan.spec.entry_draft_v1.atrPeriod,'20');
      assert.equal(savedPlan.spec.steps.length,0);
      await reviewPlan().click();
      await expect(editor).toHaveAccessibleName('审阅计划');
      await expect(editor).toContainText('等待已确认参考柱');
      await expect(editor.getByRole('button',{name:/批准/})).toHaveCount(0);
      await editor.getByRole('button',{name:'重新核验'}).click();
      await expect(editor.getByRole('button',{name:'批准计划'})).toBeVisible();
      await expect(editor).toContainText('ATR20');
      assert.equal(savedPlan.spec.steps[0].condition.signal.offset_atr_period,20);
      const saves=requests.filter(r=>r.path==='/api/trading/plans'&&r.method==='POST');
      assert.equal(saves.at(-1).body.entry_terms.hours,168);
      assert.equal(saves.at(-1).body.entry_terms.days,30);
      assert.equal(saves.at(-1).body.plan_id,'plan-entry');
      assert(!requests.some(r=>r.path.includes('approve-entry')));
      if(out)await page.screenshot({path:path.join(out,'review.png')});
      await editor.getByRole('button',{name:'批准计划'}).click();
      await expect(editor).toContainText('已重新核验');
      assert.equal(requests.filter(r=>r.path.includes('approve-entry')).length,1);
      assert.equal(requests.filter(r=>r.path.endsWith('/preview-entry')).length,2);
      assert(!requests.some(r=>r.path.endsWith('/control') || r.path.endsWith('/approve-and-start')));
      assert.deepEqual(errors,[]);
      console.log('closed market estimate, unresolved editor, reverify and ATR20 passed');
      return;
    }
    if (process.env.MOBILE_ENTRY_PREVIEW) {
      account.exit_sources={EURUSD:{composite_id:'exit-fixture',revision_id:'r1',calendar:'ny17'}};
      account.entry_indicators={EURUSD:['H4']};
      freshHoldings=true;
      if(process.env.MOBILE_ENTRY_PALETTE)await page.evaluate(()=>localStorage.setItem('mw.mobile.candles.v1',JSON.stringify({id:4,bg:0,reverse:false})));
      await page.reload();
      await plansTab.tap();
      await createPlan.tap();
      await dialog().getByRole('button',{name:/^新建计划/}).click();
      await selectSide('做空');
      await moduleTrigger('entry').click();
      await expect(editor.locator('.entry-modes button')).toHaveCount(3);
      await expect(editor.getByText(/SMA20/)).toHaveCount(0);
      await editor.getByLabel('挂单目标价').fill('1.09900');
      await editor.getByLabel('初始止损（必填）').fill('1.10100');
      await expect(editor.locator('.entry-plot')).toBeVisible();
      if(process.env.MOBILE_ENTRY_PALETTE){
        await expect(editor.locator('.entry-plot')).toHaveCSS('background-color','rgb(0, 0, 0)');
        await expect(editor.locator('.entry-plot rect').first()).toHaveAttribute('stroke','#00ff00');
      }
      const metrics=editor.locator('.entry-metrics');
      await expect(metrics).toContainText('0.05 手');
      await expect(metrics).toContainText('20 pip');
      await expect(metrics).toContainText('10.00 USD');
      const out=process.env.MOBILE_TRADING_OUTPUT;
      if(out)fs.mkdirSync(out,{recursive:true});
      async function shot(name){
        if(!out)return;
        await page.evaluate(()=>document.activeElement.blur());
        await editor.locator('.plan-entry-scroll').evaluate(el=>el.scrollTop=0);
        await page.screenshot({animations:'disabled',path:path.join(out,name+'.png')});
      }
      if(process.env.MOBILE_CHART_COLD_WARM){
        await page.setViewportSize({width:375,height:812});
        const plot=page.locator('.trade-view');
        const times=[];
        for(let i=0;i<2;i++){
          const t=Date.now();
          await editor.getByRole("button",{name:"放大价格预览"}).tap();
          await expect(plot.locator(".trade-canvas[data-ready=true]")).toBeVisible();
          times.push(Date.now()-t);
          await expect(plot).toHaveAttribute("data-bar-count","512");
          await back();
          await expect(plot).toHaveCount(0);
        }
        assert.deepEqual(errors,[]);
        console.log("chart-open-ms",...times);
        return;
      }
      for(const width of [320,375,412])for(const theme of ['light','dark'])for(const font of [14,21]){
        await page.setViewportSize({width,height:width===412?915:812});
        await page.evaluate(({theme,font})=>{
          document.querySelector('.mobile-app').dataset.theme=theme;
          document.documentElement.style.fontSize=font+'px';
        },{theme,font});
        await shot([width,theme,font].join('-'));
        assert(await editor.locator('.plan-entry-scroll').evaluate(el=>el.scrollWidth<=el.clientWidth+1),'entry editor fits '+width+'/'+font);
      }
      await page.evaluate(()=>document.documentElement.style.fontSize='14px');
      const plot=page.locator('.trade-view');
      const expand=async()=>{
        await editor.getByRole('button',{name:'放大价格预览'}).click();
        await expect(plot.locator('.trade-canvas[data-ready=true]')).toBeVisible();
      };
      const previousMetrics=await metrics.innerText();
      const tool=name=>plot.getByRole('button',{name,exact:true});
      await expand();
      await expect(plot).toHaveAttribute('data-bar-count','548');
      const view=frame=>plot.getByRole('button',{name:'查看 '+frame,exact:true});
      await expect(view('H4')).toHaveAttribute('aria-pressed','true');
      await expect(plot.locator('.trade-credit')).toHaveCount(0);
      await page.getByRole('button',{name:'图表设置',exact:true}).tap();
      await page.getByText('第三方声明',{exact:true}).tap();
      await expect(page.getByText('Apache 2.0 许可与声明')).toBeVisible();
      await back();
      await expect(plot).toBeVisible();
      const minuteRoute=url=>url.pathname.endsWith('/composites/exit-fixture/chart')&&url.searchParams.get('timeframe')==='M15';
      let stamp;
      await page.route(minuteRoute,r=>{
        const query=new URL(r.request().url()).searchParams;
        const tail=query.get('count')==='8';
        if(!stamp)stamp=Math.floor(Number(query.get('before'))/1000)*1000;
        const latest=Number(query.get('before'))>=stamp+2500;
        const bars=Array.from({length:tail?8:40},(_,i)=>{
          const end=stamp-(tail?7-i:(latest?39:40)-i)*900000;
          return {start:end-900000,end,open:'1.09900',high:'1.10200',low:'1.09600',
            close:end===stamp?'1.10123':'1.10000',source_confirmed:true,time_closed:true};
        });
        return r.fulfill({json:{bars}});
      });
      await view('M15').tap();
      await expect(view('M15')).toHaveAttribute('aria-pressed','true');
      const stable=await plot.locator('.trade-canvas canvas').first().elementHandle();
      await tool('十字线').tap();
      const locked=await plot.locator('.trade-canvas').getAttribute('data-price');
      await expect(plot).toHaveAttribute('data-bar-count','41',{timeout:8000});
      assert(await stable.evaluate(el=>el.isConnected));
      await expect(plot.locator('.trade-canvas')).toHaveAttribute('data-price',locked);
      await tool('定位最新').tap();
      await expect(plot).toHaveAttribute('data-bar-count','40');
      await expect(plot.locator('.trade-ohlc')).toContainText('1.10123');
      await page.unroute(minuteRoute);
      await view('H4').tap();
      await expect(view('H4')).toHaveAttribute('aria-pressed','true');
      await tool('全部看图周期').tap();
      await dialog().getByRole('button',{name:'M30',exact:true}).tap();
      await expect(view('M30')).toHaveAttribute('aria-pressed','true');
      await view('H4').tap();
      await expect(plot).toHaveAttribute('data-bar-count','548');
      const frameRoute=url=>url.pathname.endsWith('/composites/exit-fixture/chart')&&url.searchParams.get('timeframe')==='H1';
      let delayed;
      await page.route(frameRoute,r=>{delayed=r},{times:1});
      await view('H1').click();
      await expect.poll(()=>!!delayed).toBe(true);
      await expect(view('H4')).toHaveAttribute('aria-pressed','true');
      const originalCanvas=await plot.locator('.trade-canvas canvas').first().elementHandle();
      await view('D1').click();
      await expect(view('D1')).toHaveAttribute('aria-pressed','true');
      await delayed.fulfill({json:{bars:[]}}).catch(()=>{});
      await page.route(frameRoute,r=>r.fulfill({json:{bars:[]}}),{times:1});
      await view('H1').click();
      await expect(tool('重试 H1')).toBeVisible();
      await expect(view('D1')).toHaveAttribute('aria-pressed','true');
      assert(await originalCanvas.evaluate(el=>el.isConnected));
      await tool('重试 H1').click();
      await expect(view('H1')).toHaveAttribute('aria-pressed','true');
      await view('D1').click();
      await expect(view('D1')).toHaveAttribute('aria-pressed','true');
      await expect(plot.locator('.trade-ohlc')).toContainText('1.10500');
      await view('H4').click();
      await expect(view('H4')).toHaveAttribute('aria-pressed','true');
      await expect(plot).toHaveAttribute('data-bar-count','548');
      assert.equal(await metrics.innerText(),previousMetrics);
      for(const width of [320,375,360,812,412])for(const theme of ['light','dark'])for(const font of [14,21]){
        await page.setViewportSize({width,height:width===812?375:width===360?568:width===412?915:812});
        await page.evaluate(({theme,font})=>{
          document.querySelector('.mobile-app').dataset.theme=theme;
          document.documentElement.style.fontSize=font+'px';
        },{theme,font});
        // Finish the viewport/font transition before measuring the effect of selection.
        const height=await plot.locator('.trade-plot').evaluate(async el=>{
          await document.fonts.ready;
          let last=-1, stable=0;
          for(let i=0;i<90;i++){
            await new Promise(requestAnimationFrame);
            const h=el.getBoundingClientRect().height;
            stable=h===last && h>0 ? stable+1 : 0;
            if(stable>=4)return h;
            last=h;
          }
          throw new Error('Chart layout did not settle before selection');
        });
        await tool('十字线').click();
        await expect(plot).toHaveAttribute('data-locked','true');
        await page.waitForTimeout(120);
        assert(Math.abs((await plot.locator('.trade-plot').boundingBox()).height-height)<=1,'stable height '+width+'/'+theme+'/'+font);
        if(out)await page.screenshot({path:path.join(out,`expanded-${width}-${theme}-${font}.png`)});
        assert(await plot.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'expanded chart fits '+width+'/'+font);
        assert(await plot.evaluate(el=>['.entry-frames','.trade-bottom'].every(selector=>{
          const r=el.querySelector(selector).getBoundingClientRect();
          return r.top>=0 && r.bottom<=innerHeight;
        })),'controls within viewport '+width);
        await tool('定位最新').click();
      }
      await page.evaluate(()=>document.documentElement.style.fontSize='14px');
      await page.waitForTimeout(150);
      const touch=await context.newCDPSession(page);
      const box=await plot.locator('.trade-canvas').boundingBox();
      const finger=(type,rx=.4)=>touch.send('Input.dispatchTouchEvent',{type,touchPoints:type==='touchEnd'?[]:[{x:box.x+box.width*rx,y:box.y+box.height*.48}]});
      const pinch=(type,...xs)=>touch.send('Input.dispatchTouchEvent',{type,touchPoints:xs.map((x,id)=>({id,x:box.x+box.width*x,y:box.y+box.height*.5}))});
      await finger('touchStart');
      await touch.send('Input.dispatchTouchEvent',{type:'touchCancel',touchPoints:[]});
      await page.waitForTimeout(400);
      await expect(plot).toHaveAttribute('data-locked','false');
      await pinch('touchStart',.3,.5);
      for(let i=1;i<=5;i++)await pinch('touchMove',.3-i*.04,.5+i*.04);
      await pinch('touchEnd',.1);
      await pinch('touchEnd');
      await page.waitForTimeout(350);
      await expect(plot).toHaveAttribute('data-locked','false');
      await finger('touchStart',.15);
      await finger('touchMove',.55);
      await finger('touchEnd');
      await page.waitForTimeout(300);
      await expect(plot).toHaveAttribute('data-locked','false');
      // Inspect the center, exit selection, then round-trip through a sparse
      // daily window with no matching candle. Never anchor to the nearest day.
      await tool('十字线').tap();
      const centerTime=await plot.locator('.trade-meta span').first().innerText();
      await tool('十字线').tap();
      await view('D1').tap();
      await expect(view('D1')).toHaveAttribute('aria-pressed','true');
      await expect(plot).toHaveAttribute('data-locked','false');
      await view('H4').tap();
      await expect(view('H4')).toHaveAttribute('aria-pressed','true');
      await page.waitForTimeout(200);
      await tool('十字线').tap();
      await expect(plot.locator('.trade-meta span').first()).toHaveText(centerTime);
      await tool('定位最新').tap();
      await finger('touchStart');
      await page.waitForTimeout(650);
      await finger('touchMove',.5);
      await finger('touchEnd');
      if(out)await page.screenshot({path:path.join(out,'long-press.png')});
      await expect(plot).toHaveAttribute('data-locked','true');
      await plot.locator('.trade-canvas').tap({position:{x:120,y:90}});
      await expect(plot).toHaveAttribute('data-locked','true');
      const canvas=plot.locator('.trade-canvas');
      const drag=async(x,y,dx,dy)=>{
        const send=(type,t)=>touch.send('Input.dispatchTouchEvent',{type,touchPoints:t==null?[]:[{x:box.x+x+t*dx,y:box.y+y+t*dy}]});
        await send('touchStart',0);
        for(const t of [.25,.5,.75,1])await send('touchMove',t);
        await send('touchEnd');await page.waitForTimeout(55);
      };
      for(let i=0;i<10;i++){
        const price=await canvas.getAttribute('data-price');
        await drag(70,150,i%2?-22:22,i%2?-20:20);
        assert.notEqual(await canvas.getAttribute('data-price'),price);
      }
      const chosen=await canvas.getAttribute('data-price');
      await drag(box.width-21,140,0,-70);
      await expect(tool('恢复纵轴自动适配')).toBeVisible();
      assert.equal(await canvas.getAttribute('data-price'),chosen);
      for(let i=0;i<2;i++)await canvas.tap({position:{x:box.width-20,y:120}});
      await expect(tool('恢复纵轴自动适配')).toHaveCount(0);
      await tool('十字线').click();
      await expect(plot).toHaveAttribute('data-locked','false');
      await tool('十字线').click();
      await expect(plot).toHaveAttribute('data-locked','true');
      await tool('上一根').click();
      await tool('下一根').click();
      await tool('提高一个最小价位').click();
      if(out)await page.screenshot({path:path.join(out,'cursor.png')});
      await plot.locator('.trade-ohlc button').nth(1).click();
      await expect(plot.locator('output')).toContainText('1.10020');
      await expect(plot.locator('.trade-canvas')).toHaveAttribute('data-price','1.10020');
      await plot.getByRole('button',{name:/设为止损/}).click();
      await expect(plot).toHaveCount(0);
      await expect(editor.getByLabel('初始止损（必填）')).toHaveValue('1.10020');
      await editor.getByLabel('初始止损（必填）').fill('1.10100');
      await expand();
      if(out)await page.screenshot({path:path.join(out,'levels.png')});
      await view('D1').tap();
      await expect(view('D1')).toHaveAttribute('aria-pressed','true');
      await plot.locator('.trade-ohlc button').nth(1).tap();
      let checkedD1=false;
      await page.route(url=>url.pathname.endsWith('/exit-fixture/chart')&&url.searchParams.get('timeframe')==='D1'&&+url.searchParams.get('before')===Date.parse('2026-03-10T21:00Z'),r=>{
        checkedD1=true;
        return r.fulfill({json:{timeframe:'D1',bars:[]}});
      },{times:1});
      await tool('设为止损').tap();
      await expect(plot.getByText('表单或行情已变化，请重新选取')).toBeVisible();
      assert(checkedD1,'The selected daily bar must be verified before applying its high');
      await plot.locator('.trade-ohlc button').nth(1).tap();
      await tool('设为止损').tap();
      await expect(plot).toHaveCount(0);
      await expect(editor.getByLabel('初始止损（必填）')).toHaveValue('1.10500');
      await editor.getByLabel('初始止损（必填）').fill('1.10100');
      await page.route('**/api/market-data/resolve',r=>r.fulfill({json:{id:'exit-fixture',frames:['H4','M15']}}),{times:1});
      await expand();
      await expect(view('H4')).toHaveAttribute('aria-pressed','true');
      await expect(view('M15')).toBeEnabled();
      await expect(view('H1')).toBeDisabled();
      await tool('全部看图周期').tap();
      await expect(dialog().getByRole('button',{name:'W1',exact:true})).toBeDisabled();
      await back();
      await tool('放大 K 线').click();
      await tool('缩小 K 线').click();
      await tool('定位最新').click();
      await back();
      await expect(plot).toHaveCount(0);
      await editor.getByRole('button',{name:'止盈',exact:true}).click();
      await editor.getByLabel('止盈（选填）').fill('1.09500');
      await expect(editor.locator('.entry-explanation')).toContainText('2.00R');
      await editor.getByRole('button',{name:'移除止盈'}).click();
      await editor.getByRole('button',{name:'ATR 偏移'}).click();
      await editor.getByRole('button',{name:'收盘确认',exact:true}).click();
      await expect(editor.getByLabel('ATR14 倍数')).toHaveValue('0.3');
      await shot('atr');
      await expand();
      await plot.locator('.trade-ohlc button').last().click();
      await plot.getByRole('button',{name:/设为基准价/}).click();
      await expect(plot).toHaveCount(0);
      await expect(editor.getByLabel('基准价',{exact:true})).toHaveValue('1.10000');
      await expect(editor.getByLabel('ATR14 倍数')).toHaveValue('0.3');
      await expand();
      await plot.locator('.trade-ohlc button').nth(2).click();
      for(let i=0;i<3;i++)await tool("降低一个最小价位").click();
      await plot.getByRole('button',{name:/设为止损/}).click();
      await expect(plot.getByText(/止损需高于/)).toBeVisible();
      await plot.getByRole('button',{name:/设为止盈/}).click();
      await expect(plot).toHaveCount(0);
      await expect(editor.getByLabel('止盈（选填）')).toHaveValue('1.09987');
      await entryMode('回撤捕捉').click();
      await expect(editor.locator('.capture-offset strong').first()).toHaveText(/^1[.]099/);
      await expect(editor.locator('.capture-offset')).toContainText('等待有效参考柱');
      await expect(editor.locator('.capture-offset .entry-calculation strong')).toHaveText('—');
      await shot('capture');
      await expand();
      await tool('十字线').click();
      await expect(plot.locator('.trade-actions')).toHaveCount(0);
      await back();
      await expect(plot).toHaveCount(0);
      await entryMode('趋势线').click();
      await shot('trend');
      await expand();
      await expect(plot.getByText('参考收盘',{exact:false})).toBeVisible();
      await page.getByRole('button',{name:'编辑锚点'}).click();
      await expect(page.locator('.trend-editor .trade-canvas')).toBeVisible();
      await back();
      await expect(plot).toHaveCount(0);
      if(process.env.MOBILE_CHART_BENCH){
        const times=[];
        for(let i=0;i<20;i++){
          const t=Date.now();await expand();times.push(Date.now()-t);
          await back();await expect(plot).toHaveCount(0);
          await expect(page.locator('.trade-canvas canvas')).toHaveCount(0);
        }
        console.log('open-ms',JSON.stringify(times));
      }
      await page.reload();
      await page.getByRole('tab',{name:'订单',exact:true}).click();
      await page.getByRole('button',{name:'市价开仓',exact:true}).click();
      await page.locator('.direct-open-page .sell').first().click();
      await page.getByRole('button',{name:'图表取价'}).click();
      await expect(plot.locator('.trade-canvas[data-ready=true]')).toBeVisible();
      await plot.locator('.trade-ohlc button').nth(1).click();
      await plot.getByRole('button',{name:/设为止损/}).click();
      await expect(plot).toHaveCount(0);
      await expect(page.getByRole('textbox',{name:'止损价',exact:true})).toHaveValue('1.10020');
      assert(!requests.some(r=>r.method==='POST' && r.path.startsWith('/api/trading/')));
      assert.deepEqual(errors,[]);
      console.log('entry layout, risk preview and local-only edits passed');
      return;
    }
    if (process.env.MOBILE_SMA_ENTRY_ONLY === '1') {
      account.exit_sources = {EURUSD:{composite_id:'sma-fixture',revision_id:'verified-v1',calendar:'ny17'}};
      for (const allowed of [false,true]) {
        account.entry_indicators = {EURUSD:allowed?['H1']:[]};
        await page.goto(`http://127.0.0.1:${server.address().port}/m/trading`);
        await plansTab.tap();
        await createPlan.tap();
        await dialog().getByRole('button', {name:/^新建计划/}).click();
        await pick(symbolPicker,'EURUSD');
        await selectSide('做空');
        await moduleTrigger('entry').click();
        await expect(entryMode('指定价格')).toBeVisible();
        await expect(entryMode('趋势线')).toBeEnabled();
        await expect(editor.getByText(/SMA20/)).toHaveCount(0);
        await expect(editor.locator('.entry-modes button')).toHaveCount(3);
      }
      console.log('SMA20 stays hidden even when the account admits it');
      return;
    }
    if (process.env.MOBILE_MANAGED_EXIT_ONLY === '1' || process.env.MOBILE_LONG_LINE_ONLY === '1') {
      account.exit_sources = {EURUSD: {composite_id:'exit-fixture', revision_id:'confirmed-v1', calendar:'ny17'}};
      for (const [width, scheme] of [[320,'dark'],[375,'light'], [412,'dark']]) {
        await page.setViewportSize({width,height:812});
        await page.emulateMedia({colorScheme:scheme});
        account.plans = [];
        await page.goto(`http://127.0.0.1:${server.address().port}/m/trading`);
        await plansTab.tap();
        await createPlan.tap();
        await dialog().getByRole('button', {name:/^新建计划/}).click();
        await pick(symbolPicker, 'EURUSD');
        await selectSide('做空');
        if(process.env.MOBILE_EXIT_FOLLOWUP==='1'){
          await page.evaluate(theme=>{document.querySelector('.mobile-app').dataset.theme=theme;},scheme);
          if(width===320)await page.evaluate(()=>{document.documentElement.style.fontSize="21px";});
          await moduleTrigger('exit').click();
          await editor.getByRole('button',{name:'添加平仓规则'}).click();
          const form=page.getByRole('region',{name:'编辑平仓规则'});
          await pick(form.getByRole('combobox',{name:'触发条件'}),'盈利回撤');
          await expect(form.getByLabel('触发值')).toHaveValue('3');
          await expect(form.getByLabel('回撤幅度（R）')).toHaveValue('1');
          await form.locator('summary').click();
          await expect(form.getByLabel('执行窗口（秒）')).toHaveValue('30');
          await form.getByLabel('执行窗口（秒）').fill('60');
          await expect(form.getByRole('button',{name:'完成'})).toBeInViewport();
          assert(await form.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
          if (process.env.MOBILE_TRADING_OUTPUT) {
            fs.mkdirSync(process.env.MOBILE_TRADING_OUTPUT, {recursive:true});
            await page.screenshot({path:path.join(process.env.MOBILE_TRADING_OUTPUT, 'profit-'+width+'.png')});
          }
          await back();
          await expect(form).toHaveCount(0);
          await editor.getByRole('button',{name:/^盈利回撤 3/}).click();
          await form.locator('summary').click();
          await expect(form.getByLabel('执行窗口（秒）')).toHaveValue('60');
          await pick(form.getByRole('combobox',{name:'平仓类型'}),'时间');
          const exitTime=form.getByLabel('退出时间',{exact:true});
          await exitTime.fill('2027-03-14T02:30');
          await expect(form.getByText(/没有这个当地时刻/)).toBeVisible();
          await exitTime.fill('2027-11-07T01:30');
          await expect(form.getByRole('radio')).toHaveCount(2);
          await form.getByRole('radio',{name:/UTC-5/}).check();
          await expect(form.getByRole('radio',{name:/UTC-5/})).toBeChecked();
          await pick(form.getByRole('combobox',{name:'触发条件'}),'成交后第 N 根收盘');
          await form.getByLabel('成交后收盘根数').fill('5');
          await form.getByLabel('仅当低于指定 R').fill('0.5');
          await expect(form.getByLabel('执行窗口（秒）')).toHaveValue('1800');
          await pick(form.getByRole('combobox',{name:'平仓类型'}),'价格');
          await form.getByLabel('触发值').fill('1.07500');
          await form.getByLabel('ATR14 偏移').check();
          await expect(form.getByLabel('ATR 倍数')).toHaveValue('0.3');
          await form.getByRole('button',{name:'完成'}).click();
          await editor.getByRole('button',{name:'保存计划',exact:true}).click();
          await expect(page.getByRole('region',{name:'计划状态'}).getByText('待加入持仓',{exact:true})).toBeVisible();
          const rule=savedPlan.spec.management_rules.rules[0];
          assert.equal(rule.exit_offset.base,'1.07500');
          assert.equal(rule.exit_window_seconds,30);
          assert.equal(rule.group,true);
          continue;
        }
        if(width===320){
          await moduleTrigger('entry').click();
          await entryMode('趋势线').click();
          await editor.getByRole('button',{name:'设置趋势线'}).click();
          const line=page.locator('.trend-editor');
          const plot=line.locator('.trade-plot');
          const button=name=>line.getByRole('button',{name,exact:true});
          await expect(line.locator('.trade-canvas[data-ready="true"]')).toBeVisible({timeout:15000});
          const longLine=process.env.MOBILE_LONG_LINE_ONLY==='1';
          if(longLine){
            await page.evaluate(()=>{document.documentElement.style.fontSize='21px';});
            await plot.press('Home');
            await expect(plot).toHaveAttribute('data-rows','520');
            // The previously selected bar stays under the cursor after prepending.
            await expect(plot).toHaveAttribute('data-current','8');
            await plot.press('Home');
          } else {
            await button("D1").click();
            await expect(plot).toHaveAttribute('data-rows','4');
            await expect(plot).toHaveAttribute('aria-busy','false');
            await plot.press('Home');
          }
          await line.locator('.trend-ohlc button').nth(1).click();
          await button('确认起点 A').click();
          await expect(line.locator('.trend-marks [data-candidate=true]')).toHaveCount(1);
          if(longLine){
            await expect(plot).toHaveAttribute('data-current','509');
          }
          await button('确认终点 B').click();
          await expect(line.locator('.trend-review')).toContainText("1.10500");
          await expect(button('使用这条趋势线')).toBeEnabled();
          assert(await line.evaluate(el=>el.scrollWidth<=el.clientWidth+1));
          await expect(plot).toBeInViewport({ratio:0.98});
          await expect(button('使用这条趋势线')).toBeInViewport({ratio:0.98});
          if(process.env.MOBILE_TRADING_OUTPUT){
            fs.mkdirSync(process.env.MOBILE_TRADING_OUTPUT,{recursive:true});
            await page.screenshot({path:path.join(process.env.MOBILE_TRADING_OUTPUT,'trend-complete.png')});
          }
          await button('使用这条趋势线').click();
          await expect(line).toHaveCount(0);
          if(longLine){
            await editor.getByRole('button',{name:'编辑趋势线'}).click();
            await expect(plot).toHaveAttribute('data-rows','520');
            await button('起点 A').click();
            await button('下一根').click();
            await button('更新起点 A').click();
            await back();
            await page.getByRole('button',{name:'放弃修改'}).click();
            await expect(line).toHaveCount(0);
          }
          await editor.getByLabel('初始止损（必填）').fill('1.10700');
          if(process.env.MOBILE_QUALITY){
            await saveDraft().tap();
            await expect(editor.getByText(/行情待核验/)).toBeVisible();
            assert(!requests.some(r=>r.path.endsWith('/approve-entry') || r.path.endsWith('/preview-entry')));
            await editor.getByRole('button',{name:'重新核验'}).tap();
            await expect(saveDraft()).toBeDisabled();
            const writes=requests.filter(r=>r.path==='/api/trading/plans' && r.method==='POST');
            assert.equal(writes.length,2);
            assert.equal(savedVersion,2);
          }
          await reviewPlan().click();
          await expect(editor).toHaveAccessibleName('审阅计划');
          const entry=savedPlan.spec.steps[0];
          assert.equal(entry.condition.signal.basis,'trend');
          assert.equal(entry.condition.signal.points.length,2);
          if(longLine){
            assert.deepEqual(entry.condition.signal.points.map(p=>p.price),['1.09981','1.10490']);
            console.log('520-bar trend, weekend gap, large font and cancel edit passed');
            return;
          }
          assert.equal(entry.condition.signal.timeframe,'D1');
          assert.deepEqual(entry.condition.signal.points.map(p=>p.start),
            [Date.parse("2026-03-04T22:00Z"),Date.parse("2026-03-05T22:00Z")]);
          assert.equal(entry.intent.order_type,'sell');
          continue;
        }
        await moduleTrigger('exit').click();
        await editor.getByRole('button', {name:'添加平仓规则'}).click();
        await pick(editor.getByRole('combobox', {name:'平仓类型'}), '价格');
        await pick(editor.getByRole('combobox', {name:'触发条件'}), '收盘在线上方');
        await editor.getByRole('button', {name:'设置趋势线'}).click();
        const picker=page.locator('.trend-editor');
        const chart=picker.locator('.trade-canvas[data-ready="true"]');
        const button=name=>picker.getByRole('button',{name,exact:true});
        await expect(chart).toBeVisible({timeout:15000});
        await expect(picker.locator('iframe,input[type=range]')).toHaveCount(0);
        await expect(picker.getByText(/完整图|简洁图/)).toHaveCount(0);
        await button('上一根').click();
        await button('确认起点 A').click();
        await button('最新').click();
        await expect(button('下一根')).toBeDisabled();
        await button('确认终点 B').click();
        await expect(picker.locator('.trend-marks [data-candidate=false]')).toHaveCount(2);
        await chart.evaluate(el=>el.dataset.persistent="yes");
        await button("D1").click();
        await expect(picker.locator('.trade-plot')).toHaveAttribute('data-rows','4');
        await expect(chart).toHaveAttribute("data-persistent","yes");
        await expect(button("使用这条趋势线")).toHaveCount(0);
        await button("H4").click();
        await expect(picker.locator('.trade-plot')).toHaveAttribute('data-rows','36');
        await expect(button('终点 B')).toContainText('1.10500');
        await button('使用这条趋势线').click();
        await expect(editor.getByRole('button', {name:'编辑趋势线'})).toBeVisible();
        await editor.getByRole('button',{name:'完成',exact:true}).click();
        await editor.getByRole('button', {name:'保存计划',exact:true}).click();
        await expect(page.getByRole('region',{name:'计划状态'}).getByText('待加入持仓', {exact:true})).toBeVisible();
        const [rule] = savedPlan.spec.management_rules.rules;
        assert.equal(rule.managed_kind, 'line_above');
        assert.equal(rule.managed_exit.candle.revision_id, 'confirmed-v1');
        assert.equal(rule.managed_exit.points.length, 2);
        assert(rule.managed_exit.points[0].start < rule.managed_exit.points[1].start);
      }
      assert.deepEqual(errors, []);
      console.log('managed exit picker passed on 375px light and 412px dark touch Chromium');
      return;
    }
    await expect(overviewTab).toHaveAttribute('aria-selected', 'true');
    await expect(createPlan).toHaveCount(0);
    await plansTab.tap();
    await expect(createPlan).toBeEnabled();
    await overviewTab.tap();
    await expect(createPlan).toHaveCount(0);
    await plansTab.tap();
    await createPlan.tap();
    const menu = dialog();
    await expect(menu).toHaveAccessibleName('新建交易计划');
    await expect(menu.locator('.trading-account-name')).toHaveCount(0);
    await expect(menu).toHaveCSS('border-top-left-radius', '18px');
    await expect(menu.locator('.trading-entry-group')).toHaveCSS('border-top-left-radius', '16px');
    const buttons = menu.locator('.trading-entry-row');
    await expect(buttons).toHaveCount(3);
    await expect(buttons.nth(1)).toContainText('已有持仓');
    await expect(menu).toContainText('新建计划');
    await expect(menu).toContainText('从模板创建');
    await expect(menu).not.toContainText('持仓托管');
    await expect(menu.locator('.trading-entry-row').first()).toContainText('按需设置入场、保护、加仓和平仓');

    await menu.getByRole('button', {name: /^新建计划/}).click();
    await expect(editor).toHaveAccessibleName('新建计划');
    await expect(dialog()).toHaveCount(0);
    await expect(page.getByRole('navigation', {name: '主导航'})).toBeHidden();
    await expect(editor.locator('.trading-account-broker')).toHaveText('Synthetic Demo');
    await expect(editor.locator('.trading-account-login')).toHaveText('71028456');
    await expect(editor.locator('[data-kind="mode"]')).toHaveText('MT4 模拟');
    await expect(editor.locator('[data-kind="currency"]')).toHaveCount(0);
    await expect(editor.getByRole('button', {name: '选择已有持仓'})).toHaveCount(0);
    const templateAction = editor.getByRole('button', {name: '套用模板'});
    await expect(templateAction).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)');
    await expect(templateAction).toHaveCSS('border-top-color', 'rgba(0, 0, 0, 0)');
    const modules = ['entry', 'protection', 'add', 'exit'];
    for (const [name, icon] of [['entry', 'log-in'], ['protection', 'shield-check'], ['add', 'layers'], ['exit', 'log-out']]) {
      await expect(moduleTrigger(name)).toHaveAttribute('aria-expanded', 'false');
      await expect(editor.locator(`[data-module="${name}"]`)).toHaveCSS('border-top-left-radius', '16px');
      await expect(moduleTrigger(name).locator(`.plan-rule-glyph .lucide-${icon}`)).toBeVisible();
      await expect(moduleTrigger(name).locator('.plan-rule-glyph')).toHaveCSS('color',
        await templateAction.evaluate(el => getComputedStyle(el).color));
    }
    await expect(reviewPlan()).toBeDisabled();
    await expect(saveDraft()).toBeDisabled();
    await expect(symbolPicker.locator('[data-slot="select-value"]')).toHaveText('EURUSD');
    await expect(sidePicker.locator('[aria-pressed=true]')).toHaveCount(0);
    await expect(sidePicker).toBeInViewport();
    if (process.env.MOBILE_TRADING_OUTPUT) {
      fs.mkdirSync(process.env.MOBILE_TRADING_OUTPUT, {recursive: true});
      for (const width of [375, 412]) for (const theme of ['light', 'dark']) for (const font of [14, 21]) {
        await page.setViewportSize({width, height: 760});
        await page.evaluate(({theme, font}) => {
          document.querySelector('.mobile-app').dataset.theme = theme;
          document.documentElement.style.fontSize = `${font}px`;
        }, {theme, font});
        await expect(sidePicker).toBeInViewport();
        assert.equal(await editor.evaluate(el => el.scrollWidth <= el.clientWidth), true);
        await expect(sidePicker).toHaveCSS('min-height', '48px');
        await page.screenshot({animations: 'disabled', path: path.join(process.env.MOBILE_TRADING_OUTPUT, `scope-${theme}-${width}-${font}.png`)});
      }
      await page.setViewportSize({width: 375, height: 812});
      await page.evaluate(() => {
        document.querySelector('.mobile-app').dataset.theme = 'light';
        document.documentElement.style.fontSize = '';
      });
    }
    await selectSide('做多');
    await moduleTrigger('entry').click();
    await editor.getByLabel('挂单目标价', {exact: true}).fill('1.09800');
    await editor.getByLabel('初始止损（必填）', {exact: true}).fill('1.09500');
    await pick(editor.getByRole('combobox', {name:'手数方式'}), '固定手数');
    await editor.getByLabel('手数', {exact: true}).fill('0.02');
    await expect(editor).toContainText('Buy Limit · 1.09800');
    // Keep the chosen limit type stable while capturing the twelve layouts.
    await pick(editor.getByLabel('挂单方式'),'Buy Limit');
    await templateAction.click();
    await expect(editor).toHaveAccessibleName('套用模板');
    await back();
    await expect(editor.getByLabel('挂单目标价', {exact: true})).toHaveValue('1.09800');
    await expect(entryMode('指定价格')).toHaveAttribute('aria-pressed','true');
    await editor.getByRole('button',{name:'编辑计划名称'}).click();
    await expect(dialog().getByLabel('计划名称')).toBeVisible();
    await back();
    await expect(dialog()).toHaveCount(0);
    await back();
    await page.getByRole('alertdialog').getByRole('button', {name: '继续编辑'}).click();
    await expect(editor.getByLabel('手数', {exact: true})).toHaveValue('0.02');
    await moduleTrigger('protection').click();
    await expect(moduleTrigger('entry')).toHaveAttribute('aria-expanded', 'false');
    await editor.getByRole('button', {name: '添加保护规则'}).click();
    await editor.getByLabel('触发值', {exact: true}).fill('1');
    await moduleTrigger('add').click();
    await editor.getByRole('button',{name:'每日挂单',exact:true}).click();
    const scaleOffset=editor.getByRole('group',{name:'加仓 ATR 参数'});
    await expect(scaleOffset.getByLabel('ATR 周期',{exact:true})).toBeDisabled();
    await expect(scaleOffset.getByLabel('ATR 倍数',{exact:true})).toHaveValue('0.3');
    await editor.getByLabel('逐档手数 · 逗号分隔').fill('0.02,0.01');
    await editor.getByLabel('累计手数上限').fill('0.03');
    await editor.getByLabel('组风险上限 USD').fill('30');
    await editor.getByLabel('最小间距 pip').fill('');
    await editor.getByLabel('最小间距 pip').pressSequentially('1.5');
    await expect(editor.getByLabel('最小间距 pip')).toHaveValue('1.5');
    await editor.getByLabel('停止加仓价').fill('1.15000');
    await editor.getByRole('button',{name:'风险试算',exact:true}).click();
    await expect(editor).toContainText('假设首仓全部触损');
    assert.equal(Number(requests.filter(r=>r.path==='/api/trading/scale/estimate').at(-1).body.step.condition.scale.spacing),0.00015);
    await moduleTrigger('entry').click();
    await editor.getByLabel('初始止损（必填）',{exact:true}).fill('1.09400');
    await moduleTrigger('add').click();
    await expect(editor).not.toContainText('假设首仓全部触损');
    await moduleTrigger('entry').click();
    await editor.getByLabel('初始止损（必填）',{exact:true}).fill('1.09500');
    await moduleTrigger('add').click();
    await editor.getByLabel('最小间距 pip').fill('20');
    await editor.getByLabel('停止加仓价').fill('1.15000');
    await expect(editor.getByLabel('最多次数')).toHaveValue('2');
    await editor.getByLabel('周期回撤反转').check();
    await expect(editor).toContainText('全组每日最多成交一次');
    for(const width of [320,375,412])for(const theme of ['light','dark'])for(const font of [14,21]) {
      await page.setViewportSize({width,height:812});
      await page.evaluate(({theme,font})=>{
        document.querySelector('.mobile-app').dataset.theme=theme;
        document.documentElement.style.fontSize=font+'px';
      },{theme,font});
      await editor.getByLabel('累计手数上限').scrollIntoViewIfNeeded();
      assert(await editor.evaluate(el=>el.scrollWidth<=el.clientWidth));
      if(process.env.MOBILE_TRADING_OUTPUT)await page.screenshot({path:path.join(process.env.MOBILE_TRADING_OUTPUT,'scale-'+[width,theme,font].join('-')+'.png')});
    }
    await page.setViewportSize({width:375,height:812});
    await page.evaluate(()=>{ document.querySelector('.mobile-app').dataset.theme='light';document.documentElement.style.fontSize=''; });
    if (process.env.MOBILE_SCALE_REVIEW==='1') {
      await reviewPlan().click();
      await expect(editor).toHaveAccessibleName('审阅计划');
      await expect(editor).toContainText('下一档 0.02 手');
      assert.equal(requests.filter(r=>r.path==='/api/trading/scale/estimate').at(-1).body.replay_days,0);
      for(const [label,mode] of [['每日挂单试算','daily'],['周期反转试算','repeat']]){
        await editor.getByRole('button',{name:label}).click();
        await expect(editor).toContainText('回吐 6.00 → 12.00 USD');
        const request=requests.filter(r=>r.path==='/api/trading/scale/estimate').at(-1).body;
        assert.equal(request.mode,mode);
        if (mode==='daily') {
          await editor.getByText('逐日回放 · 假设成交').click();
          await expect(editor.getByText(/分钟线复核 · 假设成交后止损/)).toBeVisible();
          await expect(editor.getByText(/顺序或报价侧未知/)).toContainText('0 或 0.02');
        }
        assert.equal(request.atr_multiple,'1');
        assert.equal(request.entry,'1.09800');
        assert(request.add_deadline>now);
      }
      assert(!requests.some(r=>r.path.endsWith('/apply')||r.path.endsWith('/approve-entry')));
      const scenario=editor.getByRole('combobox',{name:'回撤距离'});
      for(const [name,distance,atr] of [['0.5 ATR','1.0000000000','0.5'],['30 pip','0.0030000000'],['自定距离','0.0045000000']]){
        await pick(scenario,name);
        if(name==='自定距离') await editor.getByLabel('反向 pip').fill('45');
        await expect.poll(()=>requests.filter(r=>r.path==='/api/trading/scale/estimate').at(-1).body.distance).toBe(distance);
        await expect(editor).toContainText('假设首仓全部触损');
        assert.equal(requests.filter(r=>r.path==='/api/trading/scale/estimate').at(-1).body.atr_multiple,atr);
      }
      await editor.getByText(/试算参考价/).click();
      await expect(editor.getByText(/上影 0.002/)).toBeVisible();
      await editor.getByText(/逐档推演/).click();
      await expect(editor.getByText(/合计 0.03 手/)).toBeVisible();
      for(const width of [320,375,412])for(const theme of ['light','dark'])for(const font of [14,21]){
        await page.setViewportSize({width,height:812});
        await page.evaluate(({theme,font})=>{document.querySelector('.mobile-app').dataset.theme=theme;document.documentElement.style.fontSize=font+'px'}, {theme,font});
        await editor.getByText(/试算参考价/).evaluate(e=>e.scrollIntoView({block:'center'}));
        assert(await editor.evaluate(el=>el.scrollWidth<=el.clientWidth));
        if(process.env.MOBILE_TRADING_OUTPUT)await page.screenshot({path:path.join(process.env.MOBILE_TRADING_OUTPUT,'risk-'+[width,theme,font].join('-')+'.png')});
      }
      console.log('mobile scale review passed');
      return;
    }
    await editor.getByRole('button',{name:'移除加仓'}).click();
    await editor.getByLabel('同向加仓一次').check();
    const fillScale = async (view = editor) => {
      for (const [label, value] of [['加仓触发值', '1.5'], ['加仓手数', '0.01'], ['加仓止损', '1.10000'],
        ['组风险上限（USD）', '20'], ['加仓有效小时', '30']]) {
        await view.getByLabel(label, {exact: true}).fill(value);
      }
    };
    await fillScale();
    await moduleTrigger('exit').click();
    await editor.getByRole('button', {name: '添加平仓规则'}).click();
    await editor.getByLabel('触发值', {exact: true}).fill('3');
    await editor.getByRole('button',{name:'完成',exact:true}).click();
    await moduleTrigger('entry').click();
    await expect(editor.getByLabel('挂单目标价', {exact: true})).toHaveValue('1.09800');
    assert(!requests.some(r => r.path === '/api/trading/plans' && r.method === 'POST'));
    await saveDraft().click();
    await expect(editor.getByRole('status')).toContainText('草稿已保存');
    assert(!requests.some(r => r.path === '/api/trading/preview-entry'));
    await reviewPlan().click();
    await expect(editor).toHaveAccessibleName('审阅计划');
    const save = requests.find(r => r.path === '/api/trading/plans' && r.method === 'POST');
    assert(save, 'new plan saved');
    assert.equal(save.body.spec.schema_version, 2);
    assert.equal(save.body.spec.steps[0].module, 'entry');
    assert.equal(save.body.spec.steps[0].intent.order_type, 'buy_limit');
    assert.equal(save.body.spec.steps[0].intent.price, '1.09800');
    assert.equal(save.body.spec.steps[1].module, 'protection');
    assert.deepEqual(save.body.spec.steps.map(step => step.module).sort(), [...modules].sort());
    assert.equal(requests.filter(r => r.path === '/api/trading/plans' && r.method === 'POST').length, 1);
    assert(save.body.spec.entry_deadline > now && save.body.spec.expires_at > save.body.spec.entry_deadline);
    account.blockers = ['BRIDGE_OFFLINE', 'SNAPSHOT_STALE'];
    await editor.getByRole('button', {name: '批准计划', exact: true}).click();
    await expect(editor).toContainText('已批准');
    assert(requests.some(r => r.path === '/api/trading/approve-entry'));
    assert(!requests.some(r => r.path.endsWith('/control') || r.path.endsWith('/commands') || r.path.endsWith('/apply')));
    await editor.getByRole('button', {name: '启动值守', exact: true}).click();
    await expect(editor).toContainText('值守已启动');
    assert(requests.some(r => r.path.endsWith('/control') && r.body.control === 'activate'));
    await back();
    await expect(editor).toHaveCount(0);
    await expect(plansTab).toHaveAttribute('aria-selected', 'true');

    // 2) Offline with no quote: configure a pending type and save from template.
    account.snapshot.quotes = {};
    await page.reload();
    await expect(page.locator('.trading-account-trigger')).toContainText('Synthetic Demo');
    requests.length = 0;
    await plansTab.tap();
    await createPlan.tap();
    await dialog().getByRole('button', {name: /从模板创建/}).click();
    await expect(editor).toHaveAccessibleName('从模板创建');
    await expect(editor.locator('.trading-account-name')).toHaveCount(0);
    await expect(editor).toContainText('只复制规则，不复制订单和执行记录');
    await expect(editor.getByRole('button', {name: /回落保护模板/})).toBeVisible();
    await expect(editor.locator('[aria-label="上次模板"]')).toHaveCount(0);
    await expect(editor.getByRole('button', {name: '使用模板'})).toBeEnabled();
    await expect(editor).toContainText('保护 · 1R 保本');
    await expect(editor).toContainText('平仓 · 未设置');
    await editor.getByRole('button', {name: /回落保护模板/}).click();
    await editor.getByRole('button', {name: '使用模板'}).click();
    await expect(editor).toHaveAccessibleName('新建计划');
    await moduleTrigger('entry').click();
    await expect(sidePicker.locator('[aria-pressed=true]')).toHaveText('做多');
    await expect(editor).toContainText('已套用模板');
    await editor.getByLabel('挂单目标价', {exact: true}).fill('1.10200');
    await editor.getByLabel('初始止损（必填）', {exact: true}).fill('1.09900');
    await editor.getByLabel('手数', {exact: true}).fill('0.02');
    await expect(editor).toContainText('暂无最新报价，请手动选择挂单方式');
    await editor.getByLabel('挂单方式').click();
    await page.getByRole('option',{name: 'Buy Stop'}).click();
    await expect(editor).toContainText('Buy Stop · 1.10200');
    await editor.getByText('有效期',{exact:true}).click();
    const duration=editor.locator('#plan-days');
    await expect(duration).toContainText('请重新选择');
    await reviewPlan().click();
    await expect(editor).toContainText('请重新选择管理期限');
    assert(!requests.some(r => r.path === '/api/trading/plans' && r.method === 'POST'));
    await duration.click();
    await page.getByRole('option',{name:'30 天',exact:true}).click();
    await reviewPlan().click();
    await expect(editor).toHaveAccessibleName('审阅计划');
    const templateSave = requests.filter(r => r.path === '/api/trading/plans' && r.method === 'POST').at(-1);
    assert.notEqual(templateSave.body.spec.management_end,'until_flat');
    assert.equal(templateSave.body.spec.template_source.template_id, 't-entry');
    assert.equal(templateSave.body.spec.steps[0].intent.order_type, 'buy_stop');
    await editor.getByRole('button', {name: '返回修改', exact: true}).click();
    await expect(editor.getByLabel('挂单目标价', {exact: true})).toHaveValue('1.10200');
    await editor.getByRole('button', {name: '返回计划列表', exact: true}).click();
    await expect(editor).toHaveCount(0);

    // Capture uses its own pinned source with the terminal still disconnected.
    account.capture_sources = {EURUSD: {composite_id: 'fixture', revision_id: 'approved-source', calendar: 'ny17'}};
    await page.reload();
    await plansTab.tap();
    await createPlan.tap();
    await dialog().getByRole('button', {name: /^新建计划/}).click();
    await moduleTrigger('entry').click();
    await entryMode('回撤捕捉').click();
    await selectSide('做空');
    await expect(sidePicker).toBeEnabled();
    await editor.getByText('执行限制',{exact:true}).click();
    await editor.getByLabel('最大追入距离（ATR 倍数）').fill('0.1');
    await editor.getByLabel('手数上限', {exact: true}).fill('0.1');
    await reviewPlan().click();
    await expect(editor).toHaveAccessibleName('审阅计划');
    await expect(editor).toContainText('预计 0.02 手 · 风险 9.73 USD');
    await expect(editor).toContainText('参考柱收盘');
    await expect(editor).toContainText('剩余 168 小时');
    assert.equal(savedPlan.spec.steps[0].condition.capture.revision_id, 'approved-source');
    await expect(editor.getByRole('button',{name:'仅批准',exact:true})).toBeVisible();
    await editor.getByRole('button',{name:'批准并启动值守',exact:true}).click();
    await expect(editor).toHaveCount(0);
    const starts=requests.filter(r=>r.path.endsWith('/approve-and-start'));
    assert.equal(starts.length,1);
    assert.equal(starts[0].body.token,'review');
    assert(starts[0].body.idempotency_key);
    await expect(page).toHaveURL(/trading\/plan\/demo-entry\/plan-entry/);
    await expect(page.getByText('交易思路与版本',{exact:true}).first()).toBeVisible();
    await back();
    await expect(plansTab).toBeVisible();

    // A management-only draft is saved before linking any holding.
    const holding = {status: 'position', ticket: 'fixture-holding', symbol: 'EURUSD', order_type: 'buy',
      lots: '0.10', open_price: '1.09800', sl: '1.09500', tp: '0', expected_order_hash: 'b'.repeat(64)};
    account.snapshot.orders = [holding];
    freshHoldings = true;
    account.page.orders_total = 1;
    account.blockers = [];
    account.snapshot.quotes = {EURUSD: {...quote, observed_at: Date.now()}};
    await page.reload();
    await plansTab.tap();
    const openComposer = async () => {
      await createPlan.tap();
      await dialog().getByRole('button', {name: /^新建计划/}).click();
    };
    for (const included of [['protection'], ['exit'], ['protection', 'exit'], ['add']]) {
      const exitOnly = included.length === 1 && included[0] === 'exit';
      if (exitOnly) {
        account.snapshot.instruments = [instrument, {...instrument, symbol: 'XAUUSD'}];
        account.snapshot.orders = [];
        account.page.orders_total = 0;
        await page.reload();
        await plansTab.tap();
      }
      requests.length = 0;
      await openComposer();
      if (included.includes('add')) {
        account.snapshot.orders[0].position = {position_id: 'fixture-position', manager_plan_id: 'fixture-manager',
          managed_version: 1, initial_sl: '1.09500', generation: 1};
        account.plans = [{
          ...savedPlanBody(), id: 'fixture-manager', approved_version: 1,
          approved_spec: {...savedPlan.spec, steps: [{id: 'entry', module: 'entry', intent: {action: 'open'}}]},
          conditions: [{step_id: 'entry', evidence: {position_id: 'fixture-position'}}],
        }];
        await editor.getByRole('button', {name: '返回计划列表'}).click();
        await page.reload();
        await plansTab.tap();
        await openComposer();
        await moduleTrigger('add').click();
        await editor.getByRole('button', {name: '选择原仓并设置加仓'}).click();
      } else {
        for (const name of included) {
          await moduleTrigger(name).click();
          await editor.getByRole('button', {name: name === 'protection' ? '添加保护规则' : '添加平仓规则'}).click();
          await editor.getByLabel('触发值', {exact: true}).fill(name === 'protection' ? '1' : '2');
          if(name==='exit') await editor.getByRole('button',{name:'完成',exact:true}).click();
        }
        const saveManagement = editor.getByRole('button', {name: '保存计划', exact: true});
        await expect(saveManagement).toBeDisabled();
        if (exitOnly) {
          await expect(symbolPicker.locator('[data-slot="select-value"]')).toHaveText('选择品种');
          await pick(symbolPicker, 'XAUUSD');
          await expect(saveManagement).toBeDisabled();
        }
        await selectSide(exitOnly ? '做空' : '做多');
        await saveManagement.click();
        await expect(page.getByRole('region',{name:'计划状态'}).getByText('待加入持仓', {exact: true})).toBeVisible();
        assert.equal(savedPlan.spec.steps.length, 0);
        assert.equal(savedPlan.spec.management_rules.rules.length, included.length);
        assert.equal(savedPlan.spec.management_rules.side, exitOnly ? 'sell' : 'buy');
        assert(!requests.some(r => r.path.endsWith('/preview') || r.path.endsWith('/apply')));
        await expect(page.getByRole('button', {name: /批准|启用/})).toHaveCount(0);
        if (exitOnly) {
          await page.getByRole('button', {name: '返回', exact: true}).click();
          account.snapshot.orders = [holding, {...holding, ticket: 'wrong-side', order_type: 'sell', sl: '1.10200'},
            {...holding, ticket: 'wrong-symbol', symbol: 'XAUUSD'}];
          account.page.orders_total = account.snapshot.orders.length;
          await page.reload();
          await plansTab.tap();
          await page.getByRole('button', {name: /待加入持仓/}).click();
          await expect(page.getByRole('region',{name:'计划状态'}).getByText('待加入持仓', {exact: true})).toBeVisible();
          await page.getByRole('button', {name: '编辑草稿'}).click();
          await expect(editor).toHaveAccessibleName('编辑计划');
          await expect(symbolPicker.locator('[data-slot="select-value"]')).toHaveText('XAUUSD');
          await expect(sidePicker.locator('[aria-pressed=true]')).toHaveText('做空');
          await pick(symbolPicker, 'EURUSD');
          await selectSide('做多');
          await saveManagement.click();
          await expect(page.getByRole('region',{name:'计划状态'}).getByText('待加入持仓', {exact: true})).toBeVisible();
          assert.equal(savedPlan.spec.management_rules.side, 'buy');
          assert.equal(savedPlan.spec.management_rules.rules[0].value, '2');
          assert.equal(savedPlan.spec.title, 'EURUSD · 多头退出');
          const update = requests.filter(r => r.path === '/api/trading/plans' && r.method === 'POST').at(-1);
          assert.equal(update.body.plan_id, 'plan-entry');
          assert.equal(update.body.expected_version, 1);
        }
        await page.getByRole('button', {name: '加入持仓', exact: true}).click();
      }
      await expect(page.getByText('选择持仓', {exact: true})).toBeVisible();
      assert.equal(requests.filter(r => r.path === '/api/trading/plans' && r.method === 'POST').length,
        included.includes('add') ? 0 : exitOnly ? 2 : 1);
      if (exitOnly) {
        await expect(page.getByRole('button', {name: /wrong-side|wrong-symbol/})).toHaveCount(0);
      }
      await page.getByRole('button', {name: /fixture-holding/}).click();
      if (included.includes('add')) {
        await page.getByLabel('同向加仓一次').check();
        await fillScale(page);
        for (const [label, value] of [['最大点差', '0.00030'], ['最大偏差', '0.00020'],
          ['账户风险上限（USD）', '50'], ['单笔风险上限（USD）', '10']]) {
          await page.getByLabel(label, {exact: true}).fill(value);
        }
      }
      if (included.includes('add')) await reviewPlan(page).click();
      else await page.getByRole('button', {name: /审阅加入.*1 笔/}).click();
      await expect(page.getByRole('button', {name: '批准并启用管理'})).toBeVisible();
      if (!included.includes('add')) {
        const writes = requests.filter(r => r.path === '/api/trading/plans' && r.method === 'POST');
        assert.equal(writes.at(-1).body.plan_id, 'plan-entry');
        assert.equal(writes.at(-1).body.expected_version, exitOnly ? 2 : 1);
      }
      assert.deepEqual(savedPlan.spec.steps.map(step => step.module).sort(), [...included].sort());
      assert(included.includes('add') ? Object.values(savedPlan.spec.positions).includes('fixture-position') :
        Object.values(savedPlan.spec.external).some(position => position.ticket === holding.ticket));
      assert(!requests.some(r => r.path.endsWith('/approve-entry') || r.path.endsWith('/apply') || r.path.endsWith('/commands')));
      await page.getByRole('button', {name: '查看草稿', exact: true}).click();
      await expect(editor).toHaveCount(0);
      await page.getByRole('button', {name: '返回', exact: true}).click();
      await expect(dialog()).toHaveCount(0);
      if (exitOnly) {
        account.snapshot.orders = [holding];
        account.snapshot.instruments = [instrument];
        account.page.orders_total = 1;
        await page.reload();
        await plansTab.tap();
      }
    }
    account.snapshot.orders = [];
    account.page.orders_total = 0;
    account.plans = [];
    freshHoldings = false;

    // 3) Use the full-page ticket and recover the result of an ambiguous HTTP response.
    account.snapshot.quotes = {EURUSD: quote, XAUUSD: {bid: '2345.6700000000', ask: '2345.9200000000'}};
    account.snapshot.instruments.push({...instrument, symbol: 'XAUUSD', tick_size: '0.001'});
    account.blockers = [];
    await page.reload();
    requests.length = 0;
    const openTicket = async () => {
      await page.getByRole('tab', {name: '订单', exact: true}).click();
      await page.getByRole('button', {name: '市价开仓', exact: true}).click();
    };
    await openTicket();
    const ticket = page.getByRole('region', {name: '市价开仓'});
    const submit = ticket.locator('.direct-open-submit');
    const size = ticket.getByLabel('实时估算');
    const stop = ticket.getByRole('textbox', {name: '止损价', exact: true});
    const target = ticket.getByRole('textbox', {name: '止盈价', exact: true});
    await expect(ticket).toBeVisible();
    await expect(ticket.locator('.trading-account-name')).toContainText(account.display_login);
    await expect(ticket.locator('.trading-connection-lamp')).toHaveAttribute('data-state','connected');
    await expect(ticket.locator('.trading-channel')).toHaveAttribute('data-enabled','true');
    await expect(page.getByRole('navigation', {name: '主导航'})).toBeHidden();
    await expect(dialog()).toHaveCount(0);
    await expect(ticket.getByLabel('允许亏损 USD')).toHaveValue('10');
    await expect(submit).toBeDisabled();
    const symbolSelect = ticket.getByRole('combobox', {name: /^交易品种 /});
    await symbolSelect.click();
    await expect(ticket.getByRole('option', {name: 'XAUUSD'})).toContainText('2345.670');
    await page.evaluate(() => window.dispatchEvent(new Event('mw-mobile-back', {cancelable: true})));
    await expect(symbolSelect).toHaveAttribute('aria-expanded', 'false');
    await expect(symbolSelect).toBeFocused();
    await symbolSelect.press('ArrowDown');
    await expect(ticket.getByRole('listbox')).toBeVisible();
    await page.keyboard.press('Escape');
    await expect(symbolSelect).toHaveAttribute('aria-expanded', 'false');
    await expect(symbolSelect).toBeFocused();
    await symbolSelect.press('Enter');
    // The list can be visible before the select moves keyboard focus into it.
    await expect(ticket.getByRole('option', {name: 'EURUSD', exact: true})).toBeFocused();
    await page.keyboard.press('End');
    await expect(ticket.getByRole('option', {name: 'XAUUSD', exact: true})).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(symbolSelect).toHaveAccessibleName('交易品种 XAUUSD');
    await expect(ticket.locator('.sell .direct-quote-pips')).toHaveText('67');
    await expect(ticket.locator('.sell sup')).toHaveText('0');
    await ticket.getByRole('button', {name: '返回订单'}).click();
    await openTicket();
    await expect(ticket.getByRole('combobox', {name: '交易品种 XAUUSD'})).toBeVisible();
    await ticket.getByRole('combobox', {name: '交易品种 XAUUSD'}).click();
    await expect(ticket.getByRole('group', {name: '最近使用'})).toContainText('XAUUSD');
    await ticket.getByRole('option', {name: 'EURUSD', exact: true}).click();

    account.snapshot.quotes = {};
    await page.reload();
    await openTicket();
    await expect(ticket.getByRole('status')).toContainText('等待最新 MT4 报价');
    await ticket.getByRole('button', {name:'买入 无报价'}).click();
    await expect(stop).toBeEnabled();
    await stop.fill('1.09810');
    await ticket.getByLabel('允许亏损 USD').fill('12');
    await expect(ticket.getByRole('button', {name:'10 pip · 2R'})).toBeDisabled();
    await expect(submit).toBeDisabled();
    account.snapshot.quotes = {EURUSD:quote,XAUUSD:{bid:'2345.6700000000',ask:'2345.9200000000'}};
    await page.reload();
    await openTicket();

    await ticket.getByRole('combobox', {name: '交易品种 EURUSD'}).click();
    await ticket.getByRole('option', {name: 'XAUUSD', exact: true}).click();
    await expect(ticket.locator('.sell .direct-quote-pips')).toHaveText('67');
    await expect(ticket.locator('.sell sup')).toHaveText('0');
    await ticket.getByRole('combobox', {name: '交易品种 XAUUSD'}).click();
    await ticket.getByRole('option', {name: 'EURUSD', exact: true}).click();

    const buy = ticket.getByRole('button', {name: '买入 1.10010', exact: true});
    await ticket.getByRole('button', {name: /^卖出 1/}).focus();
    await page.keyboard.press('ArrowRight');
    await expect(buy).toBeFocused();
    await page.keyboard.press('Space');
    await buy.click();
    await expect(buy).toHaveAttribute('aria-pressed', 'true');
    await expect(stop).toHaveValue('1.09810');
    await expect(target).toHaveValue('1.10410');
    await expect(size).toContainText('1.8R');
    await expect(ticket.locator('.buy sup')).toHaveText('0');
    await ticket.getByRole('button', {name: '10 pip · 2R', exact: true}).click();
    await expect(stop).toHaveValue('1.09910');
    await expect(target).toHaveValue('1.10210');
    await expect(submit).toHaveText('买入 0.08 手');
    await expect(size).toContainText('24.00 → 33.60 USD');
    account.snapshot.quotes.EURUSD = {...quote, bid: '1.0999200000', ask: '1.1001200000'};
    await expect(ticket.getByRole('button', {name: '买入 1.10012'})).toBeVisible();
    await expect(ticket.locator('.buy sup')).toHaveText('2');
    await expect(stop).toHaveValue('1.09910');
    await expect(target).toHaveValue('1.10210');
    await expect(size).toContainText('10.2 pip');
    await expect(size).toContainText('1.6R');
    await ticket.getByRole('button', {name: '10 pip · 2R', exact: true}).click();
    await expect(stop).toHaveValue('1.09912');
    await expect(target).toHaveValue('1.10212');
    await expect(ticket.getByRole('button', {name: '10 pip · 2R', exact: true})).toHaveAttribute('aria-pressed', 'true');
    await expect(size.getByRole('progressbar', {name: '账户风险占用'})).toHaveAttribute('aria-valuemax', '50');
    await target.fill('');
    await expect(size).not.toContainText('预计盈利');
    await target.fill('1.10210');
    await ticket.getByLabel('允许亏损 USD').fill('49');
    await expect(size).toContainText('0.21');
    await expect(submit).toBeEnabled();
    await ticket.getByLabel('允许亏损 USD').fill('8.00');
    failQuoteRead = true;
    await expect(submit).toBeDisabled();
    await expect(ticket.getByRole('status')).toContainText('等待最新 MT4 报价');
    await expect(ticket.getByText('MT4 报价', {exact:true})).toBeVisible();
    await expect(size).toHaveAttribute('data-stale', 'false');
    failQuoteRead = false;
    quoteAge = 20_000;
    const slightlyOld = await page.waitForResponse(r => r.ok() && new URL(r.url()).pathname === '/api/trading/direct-open');
    assert.ok(Date.now() - (await slightlyOld.json()).snapshot.quotes.EURUSD.observed_at >= 15_000);
    await expect(submit).toBeDisabled();
    await expect(ticket.getByRole('status')).toContainText('等待最新 MT4 报价');
    await expect(size).toHaveAttribute('data-stale', 'false');
    quoteAge = 40_000;
    await expect(size).toHaveAttribute('data-stale', 'true');
    await expect(ticket.getByText('MT4 报价', {exact:true})).toBeVisible();
    await expect(ticket.getByLabel('允许亏损 USD')).toBeEnabled();
    await ticket.getByRole('button', {name: '卖出 1.09992'}).click();
    await ticket.getByRole('button', {name: '20 pip · 3R'}).click();
    await expect(stop).toHaveValue('1.10192');
    await expect(target).toHaveValue('1.09392');
    await expect(size).not.toContainText('预计手数\n—');
    await ticket.getByRole('button', {name: '买入 1.10012'}).click();
    await ticket.getByRole('button', {name: '10 pip · 2R'}).click();
    await expect(stop).toHaveValue('1.09912');
    await expect(target).toHaveValue('1.10212');
    quoteAge = 0;
    referenceAge = 40000;
    await expect(ticket.getByRole('button', {name:'10 pip · 2R'})).toBeDisabled();
    await target.fill('1.10222');
    await expect(submit).toBeDisabled();
    await target.fill('1.10212');
    await expect(submit).toBeDisabled();
    referenceAge = 0;
    await expect(submit).toHaveText('买入 0.06 手');
    await expect(submit).toBeEnabled();
    await expect(stop).toBeEnabled();
    await expect(target).toBeEnabled();
    await expect(ticket.getByRole('button', {name: '30 pip · 2R'})).toBeEnabled();
    await expect(ticket.getByRole('button', {name: '卖出 1.09992'})).toBeEnabled();

    for (const theme of ['light', 'dark']) for (const width of [375, 412]) for (const font of [14, 21]) {
      await page.setViewportSize({width, height: 812});
      await page.evaluate(([value, pixels]) => {
        document.querySelector('.mobile-app').dataset.theme = value;
        document.documentElement.style.fontSize = pixels + 'px';
      }, [theme, font]);
      await expect(submit).toBeInViewport();
      await expect(ticket.getByRole('button', {name: '20 pip · 3R'})).toBeInViewport();
      assert(await ticket.locator('.direct-open-scroll').evaluate(el => el.scrollWidth <= el.clientWidth + 1), 'ticket fits width');
      if (process.env.MOBILE_TRADING_OUTPUT) {
        fs.mkdirSync(process.env.MOBILE_TRADING_OUTPUT, {recursive: true});
        await page.screenshot({path: path.join(process.env.MOBILE_TRADING_OUTPUT, `direct-${theme}-${width}-${font}.png`)});
      }
    }

    loseReceipt = true;
    directState = 'unknown';
    await submit.click();
    await expect(submit).toHaveText('正在核对券商订单');
    await expect(ticket.getByRole('status')).toContainText('结果待核对');
    await expect(submit).toBeDisabled();
    const writes = () => requests.filter(r => r.path === '/api/trading/direct-open' && r.method === 'POST');
    const [direct] = writes();
    assert.equal(writes().length, 1);
    assert.deepEqual([direct.body.symbol, direct.body.order_type, direct.body.sl, direct.body.tp, direct.body.risk_usd],
      ['EURUSD', 'buy', '1.09912', '1.10212', '8.00']);
    assert.equal(direct.body.review.price, '1.1001200000');
    assert.equal(direct.body.review.lots, '0.06');
    assert.equal(requests.filter(r => r.path === '/api/trading/plans' && r.method === 'POST').length, 0);
    await ticket.getByRole('button', {name: '返回订单'}).click();
    const restoredReceipt = page.waitForResponse(r => r.ok() && new URL(r.url()).searchParams.get('request_key') === direct.body.idempotency_key);
    await openTicket();
    assert.equal((await (await restoredReceipt).json()).command.state, 'unknown');
    await expect(ticket.getByRole('status')).toContainText('结果待核对');
    directState = 'succeeded';
    await expect(ticket.getByRole('status')).toContainText('券商已确认成交');
    await expect(ticket.getByRole('status')).toContainText('成交价 1.10012');
    await expect(submit).toHaveText('查看成交订单');
    await expect(submit).toHaveClass(/completed/);
    assert.notEqual(await submit.evaluate(el => getComputedStyle(el).backgroundColor), 'rgb(59, 130, 246)', 'completed receipt action is visually secondary');
    assert.equal(writes().length, 1, 'result lookup never resends an order');
    await submit.click();
    await expect(page.getByRole('dialog')).toHaveAccessibleName(/· .* 手$/);
    await expect(page.getByRole('dialog')).toContainText('fixture-fill');
    await page.getByRole('dialog').getByRole('button', {name:'关闭',exact:true}).click();
    await openTicket();
    await expect(submit).toHaveText('请选择买卖方向');

    // Returning from a confirmed fill opens a fresh ticket without viewing the receipt.
    account.direct_entry.daily_limit = 3;
    account.direct_entry.remaining = 2;
    await ticket.getByRole('button', {name: '卖出 1.09992'}).click();
    await submit.click();
    await expect(submit).toHaveText('查看成交订单');
    const storedReceipt = await page.evaluate(() => {
      const key = Object.keys(localStorage).find(item => item.startsWith('mw-direct-request:'));
      return [key, localStorage.getItem(key)];
    });
    await ticket.getByRole('button', {name: '返回订单'}).click();
    await openTicket();
    await expect(submit).toHaveText('请选择买卖方向');
    await expect(ticket.getByRole('textbox', {name: '止损价', exact: true})).toBeEmpty();
    await expect(ticket.getByLabel('允许亏损 USD')).toHaveValue('10');

    // An older client can leave the lookup key behind after a fill.
    await ticket.getByRole('button', {name: '返回订单'}).click();
    await page.evaluate(([key, value]) => localStorage.setItem(key, value), storedReceipt);
    await openTicket();
    await expect.poll(() => page.evaluate(key => localStorage.getItem(key), storedReceipt[0])).toBeNull();
    await expect(submit).toHaveText('请选择买卖方向');
    await expect(ticket.getByRole('status')).not.toContainText('券商已确认成交');
    await ticket.getByRole('button', {name: '卖出 1.09992'}).click();
    dropRequest = true;
    await submit.click();
    await expect(ticket.getByRole('status')).toContainText('上笔指令未受理');
    await expect(submit).toBeEnabled();
    assert.equal(writes().length, 3, 'an unaccepted request is cleared without resubmitting');
    dropRequest = false;
    rejectRequest = true;
    await submit.click();
    await expect(ticket.getByRole('status')).toContainText('报价偏差超限');
    assert.equal(await page.evaluate(key => localStorage.getItem(key), storedReceipt[0]), null);
    account.direct_entry.remaining = 0;
    await ticket.getByRole('button', {name: '买入 1.10012'}).click();
    await expect(ticket.getByRole('status')).toContainText('今日市价开仓次数已用完');
    assert.deepEqual(errors, []);
    console.log('mobile entry modes browser check passed');
  } catch(error){
    if(process.env.MOBILE_TRADING_OUTPUT){
      fs.mkdirSync(process.env.MOBILE_TRADING_OUTPUT,{recursive:true});
      await page.screenshot({path:path.join(process.env.MOBILE_TRADING_OUTPUT,'failure.png')}).catch(()=>{});
    }
    if(errors.length)console.error(errors.slice(0,3));
    throw error;
  } finally {
    await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exit(1); });
