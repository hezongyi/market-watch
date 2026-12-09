// Built mobile app, synthetic HTTP fixtures only. No broker or Android-device claim.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { chromium, expect } = require('@playwright/test');
const dist = path.resolve('dist'), out = process.env.MOBILE_TRADING_OUTPUT || '/tmp/mw-mobile-trading';
fs.mkdirSync(out, { recursive: true });
const intent = { action: 'open', symbol: 'EURUSD', rule_version: 'v1', order_type: 'buy', lots: '0.12', price: '1.10010', sl: '1.09000', tp: '1.12000', max_spread: '0.00030', max_deviation: '0.00020', max_loss_usd: '200' };
const spec = { title: '模拟计划 · 原始份额与保护检查', expires_at: Date.now() + 3600000, max_account_risk_usd: '400', steps: [{ id: 'entry', intent }, { id: 'exit', after: 'entry', intent: { ...intent, action: 'close', lots: undefined, position_step: 'entry', original_fraction: '0.5' } }] };
const review = { observed_at: Date.now(), complete: true, orders: [], history: [], history_truncated: true,
  quantity_difference: { '12345678': '0.01' }, protection_conflicts: {}, unresolved_commands: [], next_steps: ['exit'] };
const plan = { broker_review: review, id: 'plan-fixture', version: 1, approved_version: null, state: 'draft', spec, approved_spec: null, digest: 'a'.repeat(64), commands: [] };
const account = { id: 'demo-fixture', display_login: '71028456', identity: { broker: 'Synthetic Demo', server: 'isolated-demo', login: '••••456', environment: 'demo', currency: 'USD' }, blockers: [], plans: [plan], snapshot: { complete: true, balance: '10000', equity: '10000', free_margin: '9800', ea_online: true, broker_online: true, trading_allowed: true, instruments: [{ symbol: 'EURUSD', version: 'v1', lot_min: '0.01', lot_step: '0.010000000', tick_size:'0.000010000' }], quotes: { EURUSD: { bid: '1.09990', ask: '1.10010', observed_at: Date.now() } }, orders: [{ ticket: '12345678', symbol: 'EURUSD', order_type: 'buy', lots: '0.200000000', open_price: '1.10010', sl: '1.09000', tp: '1.12000', status: 'position', expected_order_hash: 'b'.repeat(64) }], history: [], history_truncated: true } };
account.equity_risk = {year:2026, calendar_year:2026, years:[2026], real_equity:'9880', percent:'-1.2', band:'normal', paused:false};
const errors = [], requests = [], streams = new Set();
const live = { ...account, id: 'live-fixture', display_login: '90317456', identity: { ...account.identity, environment: 'live', broker: account.identity.broker },
 enabled: false, blockers: ['ACCOUNT_DISABLED'], plans: [], snapshot: { ...account.snapshot, orders: [] } };
let dual = false;
let failSave = false, failSubmit = false, hideLinkedPlan = false, submitKey, saved;
const server = http.createServer(async (req, res) => {
 const url = new URL(req.url, 'http://localhost'); let raw = ''; for await (const c of req) raw += c;
 const json = (v, status = 200) => { res.writeHead(status, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(v)); };
 if (url.pathname.startsWith('/api/')) requests.push({ path: url.pathname, method: req.method, body: raw ? JSON.parse(raw) : undefined });
 if (url.pathname === '/api/session') return json({ csrf: 'test', subject: 'admin' });
 if (url.pathname === '/api/health') return json({ version: 'fixture', ntfy_configured: false, delivery_enabled: false });
 if (url.pathname === '/api/trading/accounts') return json({ items: [{ ...account, plans: account.plans.filter(p => !hideLinkedPlan || p.id !== plan.id).map(({broker_review, ...row}) => row) }, ...(dual ? [live] : [])] });
 if (url.pathname === '/api/trading/equity/history') {
  assert.equal(url.searchParams.get('granularity'), 'day');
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
 if (url.pathname === '/api/trading/execution') {
  const q = JSON.parse(raw);
  if (q.account_id !== live.id || q.environment !== 'live') return json({}, 409);
  live.enabled = q.enabled; live.blockers = q.enabled ? [] : ['ACCOUNT_DISABLED'];
  return json(live);
 }
 if (url.pathname === '/api/trading/plans/plan-fixture') return json(plan);
 if (url.pathname === '/api/trading/preview') return json({ issues: [] });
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
 if (url.pathname === '/api/trading/control') return json(plan);
 if (url.pathname === '/api/trading/events') return json({ items: [{ id: 'event-fixture', kind: 'command_unknown', observed_at: Date.now(), command_id: 'command-fixture', payload: { reason: '模拟未知结果' } }], next_cursor: null });
 if (url.pathname === '/api/settings/notifications') return json({ system_quiet_enabled: true, quiet_start: '23:00', quiet_end: '07:00', timezone: 'Asia/Shanghai' });
 if (url.pathname === '/api/advanced-charts/preferences') return json([]);
 if (url.pathname === '/api/notification-center/snapshot') return json({ events: [], cursor: 'fixture' });
 if (url.pathname === '/api/market-data/series/page') return json({ items: [], next_offset: null });
 if (url.pathname === '/api/charts/stream/events') { streams.add(res); res.writeHead(200, { 'Content-Type': 'text/event-stream' }); res.write('event: heartbeat\ndata: {}\n\n'); req.on('close', () => streams.delete(res)); return; }
 if (url.pathname.startsWith('/api/charts/stream/')) return json({ ok: true });
 if (url.pathname.startsWith('/api/')) return json({}, 404);
 let file = path.join(dist, decodeURIComponent(url.pathname));
 if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
 if (!fs.existsSync(file) && url.pathname.startsWith('/m')) file = path.join(dist, 'm/index.html');
 if (!file.startsWith(dist + path.sep) || !fs.existsSync(file)) { res.writeHead(404); return res.end(); }
 res.writeHead(200, { 'Content-Type': { '.js': 'application/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml' }[path.extname(file)] || 'application/octet-stream' }); res.end(fs.readFileSync(file));
});
(async () => {
 await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
 const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE, args: ['--no-sandbox'] });
 const context = await browser.newContext({ viewport: { width: 375, height: 812 }, isMobile: true, hasTouch: true, serviceWorkers: 'block' }), page = await context.newPage();
 page.on('pageerror', e => errors.push(e.message));
 const dialog = () => page.getByRole('dialog').last();
 const trade = page.getByRole('region', { name: '交易', exact: true });
 const nav = page.getByRole('navigation', { name: '主导航' });
 const settle = () => page.waitForTimeout(850);
 const close = async () => { const handle = await dialog().elementHandle(); await dialog().getByRole('button', { name: '关闭', exact: true }).click(); await expect.poll(() => handle.evaluate(el => el.isConnected)).toBe(false); };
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
 const shot = async name => {
  await settle();
  const surface = await dialog().count() ? dialog() : trade;
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + ' page overflow');
  assert(await surface.evaluate(el => el.scrollWidth <= el.clientWidth + 1), name + ' content overflow');
  await page.screenshot({ path: path.join(out, name + '.png') });
 };
 try {
  await page.goto('http://127.0.0.1:' + server.address().port + '/m/more');
  await expect(page.getByRole('heading', { name: '我的守望' })).toBeVisible();
  const more = page.getByRole('region',{name:'更多设置'});
  const healthRead = page.waitForRequest(req=>new URL(req.url()).pathname==='/api/health');
  await pull(more);
  await healthRead;
  assert.deepEqual(await nav.getByRole('link').allTextContents(), ['自选','图表','告警','交易','更多']);
  await page.getByRole('link', { name: '数据', exact: true }).click();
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
  for (const theme of ['light', 'dark']) for (const width of [375, 412]) for (const font of [14, 21]) {
   if (await page.locator('.mobile-app').getAttribute('data-theme') !== theme) await page.getByRole('button', { name: /显示主题/ }).click();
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
   await expect(dialog()).toHaveAccessibleName('审阅交易计划');
   await expect(dialog().getByText(/原始仓位的 50%/)).toBeVisible();
   await expect(dialog().getByText(/数量待核对，差额 0.01 手/)).toBeVisible();
   await expect(dialog().getByText(/下一步 · exit/)).toBeVisible();
   await expect(dialog().getByText('完整快照', {exact: true})).toBeHidden();
   await shot(`plan-${theme}-${width}-${font}`);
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
  await expect(channelIcon).toHaveAttribute('title','交易通道就绪');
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
  const refreshed=page.waitForResponse(r=>new URL(r.url()).pathname==='/api/trading/accounts'&&r.ok());
  await touch.send('Input.dispatchTouchEvent',{type:'touchEnd',touchPoints:[]});await refreshed;
  await expect(primary).toHaveText('9,880.00');await expect(drawdown).toHaveText('−1.20%');
  await expect(trade.locator('.trading-assets')).not.toContainText(/EURUSD|已暂停开仓/);
  await expect(trade.getByText(/逐时数据/)).toHaveCount(0);
  const facts=await trade.locator('.equity-facts dd').first().boundingBox();
  await page.touchscreen.tap(facts.x+facts.width/2,facts.y+facts.height/2);
  await expect(dialog().getByText('EURUSD 报价过期')).toBeVisible();
  await expect(dialog().getByRole('button',{name:'手动恢复开仓'})).toBeDisabled();
  await close();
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
   await expect(channelIcon).toHaveAttribute('data-state','blocked');
   account.blockers = [];
   await pull();
   await expect(channelIcon).toHaveAttribute('data-state','ready');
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
  await expect(createPlan).toHaveClass(/mobile-header-icon/);
  await expect(trade.getByRole('button', {name:'查看历史订单'})).toHaveCount(0);
  const positionRow = trade.locator('.trading-order-row').filter({hasText:'EURUSD'}).first();
  const position = positionRow;
  const pending = trade.getByRole('button', {name:/EURUSD.*buy 0\.05/});
  await expect(position).toHaveCSS('background-color','rgba(0, 0, 0, 0)');
  await expect(position).toHaveCSS('border-top-width','0px');
  for (const width of [375,412]) for (const theme of ['light','dark']) for (const font of [14,21]) {
    await page.setViewportSize({width,height:812});
    await page.evaluate(({theme,font})=>{
      document.querySelector('.mobile-app').dataset.theme=theme;
      document.documentElement.style.fontSize=font+'px';
    },{theme,font});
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
  await expect(dialog()).toHaveAccessibleName('订单详情');
  await expect(dialog().getByText('#12345678')).toBeVisible();
  await expect(dialog().getByText(/市价买入 0[.]20 手/)).toBeVisible();
  await expect(dialog().getByText('1.09 / 1.12')).toBeVisible();
  await dialog().getByRole('button', { name: '平仓', exact: true }).click();
  await expect(dialog().getByLabel('手数')).toHaveValue('0.200000000');
  await expect(dialog().getByText(/部分平仓/)).toBeVisible();
  await close();
  const sellOrder = {...account.snapshot.orders[0], ticket:'sell-fixture', symbol:'SILVER', order_type:'sell', lots:'0.20300000'};
  account.snapshot.instruments.push({symbol:'SILVER',lot_step:'0.001',tick_size:'0.001'});
  account.snapshot.orders.push(sellOrder);
  await pull();
  const sellRow = trade.getByRole('button',{name:/SILVER.*sell 0[.]203/});
  await expect(sellRow).toHaveAccessibleName(/当前价 —/);
  sellOrder.valuation = {bid:'1.091',ask:'1.098',tick_size:'0.001',observed_at:Date.now()};
  await pull();
  await expect(sellRow).toHaveAccessibleName(/当前价 1[.]0980/);
  account.snapshot.quotes.SILVER = {bid:'1.090',ask:'1.092',observed_at:sellOrder.valuation.observed_at+1000};
  await pull();
  await expect(sellRow).toHaveAccessibleName(/当前价 1[.]0920/);
  account.snapshot.orders.pop();
  account.snapshot.instruments.pop();
  delete account.snapshot.quotes.SILVER;
  account.snapshot.orders.push({...account.snapshot.orders[0], ticket:'99999999', status:'pending', order_type:'buy_limit', lots:'0.05'});
  await pull();
  await pending.tap();
  await dialog().getByRole('button', { name:'撤单', exact:true }).click();
  await expect(dialog().getByRole('heading', { name:'风险限制' })).toBeVisible();
  await expect(dialog().getByText(/#99999999/)).toBeVisible();
  await close();
  account.snapshot.orders.pop();
  await pull();
  await expect(pending).toHaveCount(0);
  await position.tap();
  await dialog().getByRole('button', { name: '修改', exact: true }).click();
  await dialog().getByRole('button', { name: /下一步/ }).click();
  await expect(dialog().getByRole('alert')).toContainText('至少一项修改');
  await close();
  await createPlan.click();
  await expect(dialog()).toHaveAccessibleName('新建交易计划');
  await expect(dialog().getByLabel('最大点差')).toHaveCount(0);
  await shot('order-entry');
  await dialog().getByRole('button', { name: /下一步/ }).click();
  await expect(dialog().getByLabel('手数')).toBeFocused();
  await dialog().getByLabel('手数', { exact: true }).fill('0.10');
  await page.evaluate(() => dispatchEvent(new Event('mw-mobile-back', { cancelable: true })));
  await expect(page.getByRole('alertdialog')).toBeVisible();
  await page.getByRole('alertdialog').getByRole('button', { name: /继续编辑|取消/ }).click();
  await expect(dialog().getByLabel('手数', { exact: true })).toHaveValue('0.10');
  for (const [label, value] of [['市价参考', '1.10010'], ['止损', '1.09000'], ['止盈（选填）', '1.12000']]) await dialog().getByLabel(label, { exact: true }).fill(value);
  await dialog().getByRole('button', { name: /下一步/ }).click();
  await expect(dialog().getByText(/风险上限以 USD 填写/)).toBeVisible();
  await dialog().getByRole('button', { name: '上一步' }).click();
  await expect(dialog().getByLabel('市价参考')).toHaveValue('1.10010');
  await dialog().getByRole('button', { name: /下一步/ }).click();
  for (const [label, value] of [['最大点差', '0.00030'], ['最大成交偏离', '0.00020'], ['单步风险上限 USD', '200'], ['账户累计风险上限 USD', '400']]) await dialog().getByLabel(label, { exact: true }).fill(value);
  await page.setViewportSize({ width: 375, height: 480 });
  await dialog().getByRole('button', { name: '保存并审阅' }).scrollIntoViewIfNeeded(); await shot('form-short');
  failSave = true; await dialog().getByRole('button', { name: '保存并审阅' }).click();
  await expect(dialog().getByRole('alert')).toContainText('模拟保存超时');
  await dialog().getByRole('button', { name: '保存并审阅' }).click();
  const saves = requests.filter(r => r.path === '/api/trading/plans'); assert.equal(saves.length, 2); assert.deepEqual(saves[0].body, saves[1].body);
  assert.equal(requests.filter(r => ['/api/trading/approve','/api/trading/commands'].includes(r.path)).length, 0);
  failSubmit = true; await dialog().getByRole('button', { name: '确认提交到模拟账户' }).click();
  await expect(dialog().getByRole('alert')).toContainText('回执暂未收到');
  await dialog().getByRole('button', { name: '查询同一请求' }).click();
  await expect(dialog().getByRole('status')).toContainText('已受理'); await shot('accepted-not-filled'); await close();
  assert.equal(requests.filter(r => r.path === '/api/trading/approve').length, 1);
  account.blockers = ['RESULT_UNKNOWN']; await pull();
  await expect(trade.getByText(/存在未知结果/)).toBeVisible(); await expect(trade.getByRole('button', { name: '新建交易计划' })).toBeDisabled();
  await trade.getByRole('tab',{name:'记录',exact:true}).tap();
  await expect(trade.getByText('交易结果未知', { exact: true })).toBeVisible();
  await trade.getByText('券商历史', {exact:true}).tap();
  await expect(trade.getByText('暂无券商历史', { exact: true })).toBeVisible();
  account.snapshot.history = [
   {...account.snapshot.orders[0], ticket:'closed-fixture', status:'closed', profit:'12.345', commission:'-0.200', swap:'-0.005', broker_time:'2026.12.08 10:30:00'},
   {...account.snapshot.orders[0], ticket:'cancel-fixture', status:'cancelled', order_type:'buy_limit', broker_time:'2026.12.08 12:00:00'}
  ];
  await pull();
  const closedRow = trade.locator('.trading-order-row').filter({hasText:'平仓 2026.12.08'});
  await expect(closedRow).toContainText('+12.14');
  await closedRow.tap();
  await expect(dialog()).toHaveAccessibleName('历史订单详情');
  await expect(dialog().getByText('#closed-fixture')).toBeVisible();
  await expect(dialog().getByRole('button',{name:'平仓',exact:true})).toHaveCount(0);
  await close();
  await expect(trade.locator('.trading-order-row').filter({hasText:/已撤单.*撤单 2026.12.08/})).toBeVisible();
  await trade.getByText('券商历史', { exact: true }).click();
  const downloadPromise = page.waitForEvent('download'); await trade.getByRole('button', { name: '导出当前记录' }).click();
  const download = await downloadPromise; assert(JSON.parse(fs.readFileSync(await download.path(), 'utf8')).events[0].id === 'event-fixture');
  await context.setOffline(true); await page.evaluate(() => dispatchEvent(new Event('offline')));
  await expect(channelIcon).toHaveAttribute('data-state','blocked');
  await expect(trade.getByText(/当前离线/)).toBeVisible(); await shot('unknown-offline');
  await expect(trade.getByText('交易结果未知', { exact: true })).toBeVisible();
  await context.setOffline(false); await page.evaluate(() => dispatchEvent(new Event('online')));
  await nav.getByRole('link', { name: '更多' }).click();
  hideLinkedPlan = true; account.blockers = [];
  const writesBefore = requests.filter(r => r.path.startsWith('/api/trading/') && r.method === 'POST').length;
  await page.goto('http://127.0.0.1:' + server.address().port + '/m/more?panel=trading&account=demo-fixture&plan=plan-fixture&command=command-fixture');
  await expect(dialog()).toHaveAccessibleName('审阅交易计划');
  await expect(dialog().getByText(spec.title, { exact: true })).toBeVisible();
  assert.equal(requests.filter(r => r.path.startsWith('/api/trading/') && r.method === 'POST').length, writesBefore, 'notification plan link is read only');
  await dialog().getByRole('button', { name: '批准当前版本', exact: true }).click();
  await expect(dialog().getByRole('button', { name: '批准当前版本', exact: true })).toHaveCount(0);
  await expect(dialog().getByRole('button', { name: '激活批准计划', exact: true })).toBeVisible();
  await expect(page).toHaveURL(/\/m\/trading\?account=demo-fixture&plan=plan-fixture&command=command-fixture$/);
  await close();
  await nav.getByRole('link', { name: '更多' }).click();
  const reads = requests.filter(r => r.path === '/api/trading/accounts').length;
  await page.waitForTimeout(3300);
  assert.equal(requests.filter(r => r.path === '/api/trading/accounts').length, reads, 'leaving stops account polling');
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
  const rowChannel = mode => dialog().getByRole('radio', {name:new RegExp(mode)}).locator('.trading-channel');
  await expect(rowChannel('模拟')).toHaveAttribute('data-state','ready');
  await expect(rowChannel('实盘')).toHaveAttribute('data-state','closed');
  live.blockers.push('BROKER_ONLINE');
  await expect(rowChannel('实盘')).toHaveAttribute('data-state','blocked');
  await expect(rowChannel('模拟')).toHaveAttribute('data-state','ready');
  live.blockers = ['ACCOUNT_DISABLED'];
  await expect(rowChannel('实盘')).toHaveAttribute('data-state','closed');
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
    if (font === 14) assert(geometry.aligned, 'account number and tags fit the second line');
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
  await expect(rowChannel('实盘')).toHaveAttribute('data-state','ready');
  await expect(dialog().getByRole('radio', {name:/模拟/})).toBeChecked();
  await liveSwitch().click();
  await dialog().getByRole('button', {name:'确认关闭实盘交易'}).click();
  await expect(liveSwitch()).not.toBeChecked();
  await dialog().getByRole('radio', {name:/实盘/}).click();
  await expect(dialog()).toHaveCount(0);
  await expect(channelIcon).toHaveAttribute('title','账户交易已关闭');
  await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
  await expect(choose.locator('[data-slot=badge]')).toHaveText(['MT4 实盘','USD']);
  await trade.getByRole('tab', {name:'计划',exact:true}).click();
  await expect(trade.getByText(/暂无计划/)).toBeVisible();
  await trade.getByRole('tab', {name:'订单',exact:true}).click();
  await expect(trade.getByRole('button', {name:'新建交易计划'})).toBeEnabled();
  await choose.click(); await dialog().getByRole('radio', {name:/模拟/}).click();
  await expect(choose).toContainText('模拟');
  assert.equal(requests.filter(r => r.path === '/api/trading/execution').length, 2);
  await expect(channelIcon).toHaveAttribute('data-state','ready');
  await expect(trade.getByRole('button',{name:'刷新状态'})).toHaveCount(0);
  // Returning must paint the selected account before the network response.
  await choose.click(); await dialog().getByRole('radio', {name:/实盘/}).click();
  await nav.getByRole('link',{name:'更多'}).click();
  let releaseReturn;
  const waitReturn = new Promise(resolve => {releaseReturn=resolve;});
  const heldReturn = async route => {await waitReturn; await route.continue();};
  await page.route('**/api/trading/accounts', heldReturn);
  try {
   await open();
   await expect(choose.locator('.trading-account-login')).toHaveText(live.display_login);
   await expect(trade.locator('.equity-facts dd').first()).toHaveText('10,000.00');
   await expect(channelIcon).toHaveAttribute('data-state','blocked');
   live.snapshot.equity='10050';
  } finally {releaseReturn();}
  await expect(trade.locator('.equity-facts dd').first()).toHaveText('10,050.00');
  await page.unroute('**/api/trading/accounts',heldReturn);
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
  await expect(channelIcon).toHaveAttribute('data-state','ready');
  // A request can hang after the last successful poll while navigator is still online.
  let release;
  const held = new Promise(resolve => { release = resolve; });
  await page.route('**/api/trading/accounts', async route => { await held; await route.continue(); });
  await pull();
  try {
   await expect(channelIcon).toHaveAttribute('data-state','blocked',{timeout:18000});
  } finally { release(); }
  await expect(channelIcon).toHaveAttribute('data-state','ready');
  assert.deepEqual(errors, []);
  fs.writeFileSync(path.join(out, 'proof.json'), JSON.stringify({ checks: ['CHF native money / USD risk; consolidated account channel and stalled poll expiry', 'eight viewport/theme/font combinations', 'native touch follows finger before release', 'system back returns from review to trading tab', 'More data entry and return', 'leaving trading stops polling', 'original fraction review', 'dirty form cancel preserves fields', 'short form viewport', 'save retry same body and key', 'approve once, submit retry same key', 'accepted distinct from filled', 'unknown freezes writes', 'events export', 'offline preserves events', 'notification plan link reads without mutations'], errors }, null, 2));
  console.log('mobile trading browser acceptance passed: ' + out);
 } finally { for (const s of streams) s.end(); await context.close(); await browser.close(); server.closeAllConnections(); await new Promise(resolve => server.close(resolve)); }
})().catch(e => { console.error(e); process.exitCode = 1; });
