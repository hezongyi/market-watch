// Built mobile app with synthetic HTTP fixtures: three plus-menu entry modes.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const { chromium, expect } = require('@playwright/test');

const dist = path.resolve(process.env.MOBILE_TRADING_DIST || 'dist');
const now = Date.now();
const quote = {bid: '1.09990', ask: '1.10010', observed_at: now, broker_time: 'fixture'};
const instrument = {symbol: 'EURUSD', version: 'v1', lot_min: '0.01', lot_step: '0.010000000',
  lot_max: '100', tick_size: '0.000010000', tick_value: '1', stop_distance: '0.00010',
  freeze_distance: '0.00010', margin_per_lot: '100', trade_allowed: true};
const account = {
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
  body: {slots: [], required: ['symbol','price','sl','tp','lots'],
    steps: [
      {id: 'rule1', module: 'entry', intent: {action: 'open', order_type: 'buy', sizing: 'fixed_lots_v1'},
        condition: {kind: 'immediate', source: 'mt4_exit_v1'}, priority: 0, requires_break_even: false},
      {id: 'rule2', module: 'protection', intent: {action: 'modify', position_step: 'rule1',
        sl_policy: 'entry_break_even_v1', sizing: 'fixed_lots_v1'}, trigger: null, targets: [],
        condition: {kind: 'at_or_above', source: 'mt4_r_v1', threshold: '1'}, priority: 0, requires_break_even: false},
    ]},
}];
const requests = [];
let savedPlan;
const savedPlanBody = () => ({
  id: 'plan-entry', version: 1, approved_version: null, digest: 'a'.repeat(64),
  state: 'draft', commands: [], timeline: [], conditions: [], spec: savedPlan?.spec,
  approved_spec: null, broker_review: {orders: [], history: [], next_steps: [], protection_conflicts: {}},
});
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
  if (url.pathname === '/api/session') return json({csrf: 'test', subject: 'admin'});
  if (url.pathname === '/api/health') return json({version: 'fixture', ntfy_configured: false, delivery_enabled: false});
  if (url.pathname === '/api/settings/notifications') return json({system_quiet_enabled: true, quiet_start: '23:00', quiet_end: '07:00', timezone: 'Asia/Shanghai'});
  if (url.pathname === '/api/trading/accounts') return json({items: [account]});
  if (url.pathname === '/api/trading/accounts/summary') return json({items: [{...account, plans: []}]});
  if (url.pathname === '/api/trading/state' || url.pathname === '/api/trading/overview') return json(account);
  if (url.pathname === '/api/trading/templates') {
    const cursor = Number(url.searchParams.get('cursor') || 0);
    return json({items: cursor ? [] : templates, next_cursor: null});
  }
  if (url.pathname === '/api/trading/plans' && req.method === 'POST') {
    savedPlan = {spec: body.spec};
    return json(savedPlanBody());
  }
  if (url.pathname === '/api/trading/preview-entry') {
    return json({issues: [], version: 1, approved_version: null, digest: 'a'.repeat(64),
      review_digest: 'd'.repeat(64), immediate: ['entry'], ticket: '', lots: '', entry: '', initial_sl: '',
      steps: [{step_id: 'entry', state: 'pending', module: 'entry'}]});
  }
  if (url.pathname === '/api/trading/approve-entry' || url.pathname === '/api/trading/control') {
    const start = url.pathname.endsWith('/control');
    return json({...savedPlanBody(), approved_version: 1, approved_spec: savedPlan.spec,
      state: start ? 'active' : 'approved',
      entry_preparation: {mode: savedPlan.spec.steps[0].condition?.capture ? 'capture' : 'pending', started_at: start ? Date.now() : null}});
  }
  if (url.pathname === '/api/trading/direct-open') {
    account.direct_entry.used += 1;
    account.direct_entry.remaining = Math.max(0, account.direct_entry.daily_limit - account.direct_entry.used);
    return json({id: 'direct-command-12345678', account_id: account.id, request_id: body.idempotency_key,
      plan_id: 'hidden-direct-plan', version: 1, step_id: 'entry', state: 'accepted',
      payload: {action: 'open', symbol: body.symbol, order_type: body.order_type, sl: body.sl,
        max_loss_usd: '10'}, expires_at: now + 30000, updated_at: now, result: null});
  }
  if (url.pathname.startsWith('/api/')) return json({}, 404);
  let file = path.join(dist, decodeURIComponent(url.pathname));
  if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
  if (!fs.existsSync(file) && url.pathname.startsWith('/m')) file = path.join(dist, 'm/index.html');
  if (!file.startsWith(dist + path.sep) || !fs.existsSync(file)) { res.writeHead(404); return res.end(); }
  res.writeHead(200, {'Content-Type': {'.js': 'application/javascript', '.css': 'text/css', '.html': 'text/html'}[path.extname(file)] || 'application/octet-stream'});
  res.end(fs.readFileSync(file));
});

(async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch({executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE, args: ['--no-sandbox', '--disable-dev-shm-usage']});
  const context = await browser.newContext({viewport: {width: 375, height: 812}, isMobile: true, hasTouch: true, serviceWorkers: 'block'});
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const dialog = () => page.getByRole('dialog').last();
  try {
    await page.goto(`http://127.0.0.1:${server.address().port}/m/trading`);
    await page.getByRole('button', {name: '新建交易计划'}).click();
    const menu = dialog();
    await expect(menu).toHaveAccessibleName('新建交易计划');
    const identity = menu.locator('.trading-create-account');
    await expect(identity.locator('.trading-account-broker')).toHaveText('Synthetic Demo');
    await expect(identity.locator('.trading-account-login')).toHaveText('71028456');
    await expect(identity.locator('[data-kind="mode"]')).toHaveText('MT4 模拟');
    await expect(menu).toHaveCSS('border-top-left-radius', '18px');
    await expect(menu.locator('.trading-entry-group')).toHaveCSS('border-top-left-radius', '16px');
    const buttons = menu.locator('.trading-entry-row');
    await expect(buttons).toHaveCount(3);
    await expect(menu).toContainText('新的入场');
    await expect(menu).toContainText('从模板创建');
    await expect(menu).toContainText('市价开仓');
    await expect(menu).not.toContainText('持仓托管');
    await expect(menu).toContainText('今日剩余 2/2 次');
    await expect(menu.locator('.trading-entry-row').first()).toContainText('先确定入场和初始止损，成交后可以再补规则');

    // 1) New pending plan: user enters a target; system derives plain-language
    // pullback buy and internally records buy_limit.
    await menu.getByRole('button', {name: /新的入场/}).click();
    await expect(dialog()).toHaveAccessibleName('新建交易计划');
    await dialog().getByLabel('挂单目标价', {exact: true}).fill('1.09800');
    await dialog().getByLabel('初始止损（必填）', {exact: true}).fill('1.09500');
    await dialog().getByLabel('手数', {exact: true}).fill('0.02');
    await expect(dialog()).toContainText('价格回落到 1.09800 时买入');
    await dialog().getByText('成交后管理（可选）').click();
    await dialog().getByRole('button', {name: '添加持仓规则'}).click();
    await dialog().getByLabel('触发值', {exact: true}).fill('1');
    await dialog().getByRole('button', {name: '保存并审阅'}).click();
    await expect(dialog()).toContainText('审阅交易计划');
    const save = requests.find(r => r.path === '/api/trading/plans' && r.method === 'POST');
    assert(save, 'new plan saved');
    assert.equal(save.body.spec.schema_version, 2);
    assert.equal(save.body.spec.steps[0].module, 'entry');
    assert.equal(save.body.spec.steps[0].intent.order_type, 'buy_limit');
    assert.equal(save.body.spec.steps[0].intent.price, '1.09800');
    assert.equal(save.body.spec.steps[1].module, 'protection');
    assert(save.body.spec.entry_deadline > now && save.body.spec.expires_at > save.body.spec.entry_deadline);
    account.blockers = ['BRIDGE_OFFLINE', 'SNAPSHOT_STALE'];
    await dialog().getByRole('button', {name: '批准计划', exact: true}).click();
    await expect(dialog()).toContainText('已批准');
    assert(requests.some(r => r.path === '/api/trading/approve-entry'));
    assert(!requests.some(r => r.path.endsWith('/control') || r.path.endsWith('/commands') || r.path.endsWith('/apply')));
    await dialog().getByRole('button', {name: '启动值守', exact: true}).click();
    await expect(dialog()).toContainText('值守已启动');
    assert(requests.some(r => r.path.endsWith('/control') && r.body.control === 'activate'));
    await dialog().getByRole('button', {name: '关闭', exact: true}).click();
    await expect(dialog()).toHaveCount(0);

    // 2) Offline with no quote: configure a pending type and save from template.
    account.snapshot.quotes = {};
    await page.reload();
    await expect(page.locator('.trading-account-trigger')).toContainText('Synthetic Demo');
    requests.length = 0;
    await page.getByRole('button', {name: '新建交易计划'}).click();
    await dialog().getByRole('button', {name: /从模板创建/}).click();
    await expect(dialog()).toHaveAccessibleName('从模板创建');
    await expect(dialog()).toContainText('只复制规则，不复制订单和执行记录');
    await expect(dialog().getByRole('button', {name: /回落保护模板/})).toBeVisible();
    await expect(dialog()).toContainText('保护 · 1R 保本');
    await expect(dialog()).toContainText('平仓 · 未设置');
    await dialog().getByRole('button', {name: /回落保护模板/}).click();
    await dialog().getByRole('button', {name: '使用模板'}).click();
    await expect(dialog()).toHaveAccessibleName('新建交易计划');
    await expect(dialog().getByLabel('交易方向')).toBeVisible();
    await expect(dialog()).toContainText('已套用模板');
    await dialog().getByLabel('挂单目标价', {exact: true}).fill('1.10200');
    await dialog().getByLabel('初始止损（必填）', {exact: true}).fill('1.10500');
    await dialog().getByLabel('手数', {exact: true}).fill('0.02');
    await expect(dialog()).toContainText('暂无最新报价，请手动选择挂单方式');
    await dialog().getByLabel('挂单方式').click();
    await page.getByRole('option',{name: '突破买入'}).click();
    await expect(dialog()).toContainText('价格突破 1.10200 时买入');
    await dialog().getByRole('button', {name: '保存并审阅'}).click();
    await expect(dialog()).toContainText('审阅交易计划');
    const templateSave = requests.filter(r => r.path === '/api/trading/plans' && r.method === 'POST').at(-1);
    assert.equal(templateSave.body.spec.template_source.template_id, 't-entry');
    assert.equal(templateSave.body.spec.steps[0].intent.order_type, 'buy_stop');
    await dialog().getByRole('button', {name: '关闭', exact: true}).click();
    await expect(dialog()).toHaveCount(0);

    // Capture uses its own pinned source with the terminal still disconnected.
    account.capture_sources = {EURUSD: {composite_id: 'fixture', revision_id: 'approved-source', calendar: 'ny17'}};
    await page.reload();
    await page.getByRole('button', {name: '新建交易计划'}).click();
    await dialog().getByRole('button', {name: /新的入场/}).click();
    await dialog().getByRole('combobox', {name: '入场方式'}).click();
    await page.getByRole('option', {name: '条件值守 · 回撤做空'}).click();
    await dialog().getByLabel('最大追入距离（ATR 倍数）').fill('0.1');
    await dialog().getByLabel('手数上限', {exact: true}).fill('0.1');
    await dialog().getByRole('button', {name: '保存并审阅'}).click();
    await expect(dialog()).toContainText('审阅交易计划');
    assert.equal(savedPlan.spec.steps[0].condition.capture.revision_id, 'approved-source');
    await dialog().getByRole('button', {name: '批准计划', exact: true}).click();
    await dialog().getByRole('button', {name: '启动值守', exact: true}).click();
    await expect(dialog()).toContainText('值守已启动');
    await dialog().getByRole('button', {name: '关闭', exact: true}).click();
    await expect(dialog()).toHaveCount(0);

    // 3) Controlled market open: fixed risk + daily quota, no plan created.
    account.snapshot.quotes = {EURUSD: {...quote, observed_at: Date.now()}};
    account.blockers = [];
    await page.reload();
    requests.length = 0;
    await page.getByRole('button', {name: '新建交易计划'}).click();
    await dialog().getByRole('button', {name: /市价开仓/}).click();
    await expect(dialog()).toHaveAccessibleName('市价开仓');
    await dialog().getByLabel('止损价（必填）', {exact: true}).fill('1.09610');
    await dialog().getByLabel('止盈价（选填）', {exact: true}).fill('1.10610');
    await expect(dialog()).toContainText('预计手数');
    await dialog().getByRole('button', {name: /下一步：确认市价开仓/}).click();
    await expect(dialog()).toContainText('固定风险');
    await dialog().getByRole('button', {name: /确认市价开仓（剩余 2 次）/}).click();
    await expect(dialog()).toContainText('已受理');
    const direct = requests.find(r => r.path === '/api/trading/direct-open');
    assert(direct, 'direct open posted');
    assert.equal(direct.body.symbol, 'EURUSD');
    assert.equal(direct.body.order_type, 'buy');
    assert.equal(direct.body.sl, '1.09610');
    assert.equal(requests.filter(r => r.path === '/api/trading/plans' && r.method === 'POST').length, 0,
      'direct open must not create a plan');
    await dialog().getByRole('button', {name: '关闭', exact: true}).click();
    await expect(dialog()).toHaveCount(0);
    await page.waitForTimeout(700);
    await page.getByRole('button', {name: '新建交易计划'}).click();
    await expect(dialog()).toContainText('今日剩余 1/2 次');
    await dialog().getByRole('button', {name: /市价开仓/}).click();
    await dialog().getByLabel('止损价（必填）', {exact: true}).fill('1.09610');
    await dialog().getByRole('button', {name: /下一步：确认市价开仓/}).click();
    await dialog().getByRole('button', {name: /确认市价开仓（剩余 1 次）/}).click();
    await expect(dialog()).toContainText('已受理');
    await dialog().getByRole('button', {name: '关闭', exact: true}).click();
    await expect(dialog()).toHaveCount(0);
    await page.waitForTimeout(700);
    await page.getByRole('button', {name: '新建交易计划'}).click();
    await expect(dialog().getByRole('button', {name: /市价开仓/})).toBeDisabled();
    await expect(dialog()).toContainText('今日次数已用完');
    assert.deepEqual(errors, []);
    console.log('mobile entry modes browser check passed');
  } finally {
    await browser.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exit(1); });
