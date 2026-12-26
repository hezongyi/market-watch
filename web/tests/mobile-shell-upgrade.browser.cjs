// Two built mobile releases, real service workers and the actual More > update UI.
// Run from web/ with MOBILE_PREVIOUS_DIST pointing at the previous build.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium, expect } = require('@playwright/test');

const previous = process.env.MOBILE_PREVIOUS_DIST;
assert.ok(previous, 'Set MOBILE_PREVIOUS_DIST to a previous mobile build');
const current = path.resolve('dist');
let deployed = previous;
let damageEntry = false;
const missing = new Set();
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://localhost');
  const send = (status, type, body) => {res.writeHead(status, {'Content-Type':type}); res.end(body);};
  if (url.pathname.startsWith('/api/')) {
    const replies = {
      '/api/session': {subject:'admin', csrf:'fixture'},
      '/api/health': {version:'fixture', ntfy_configured:false, delivery_enabled:false},
      '/api/advanced-charts/preferences': [],
      '/api/notification-center/snapshot': {events:[], cursor:'fixture'},
    };
    return send(200, 'application/json', JSON.stringify(replies[url.pathname] ?? {}));
  }
  // Reproduce a previously cached /m/ response while the new assets are deployed.
  if (damageEntry && /^\/m\/index\.[a-f0-9]+\.html$/.test(url.pathname)) {
    return send(200, 'text/html', fs.readFileSync(path.join(previous,'m/index.html')));
  }
  const entry = url.pathname === '/m/' || url.pathname === '/m/more';
  const file = entry ? path.join(deployed,'m/index.html') : path.join(deployed,url.pathname);
  if (!fs.existsSync(file)) {
    missing.add(url.pathname);
    return send(404, 'text/plain', 'Not found');
  }
  const type = {'.js':'application/javascript','.html':'text/html','.css':'text/css','.json':'application/json','.svg':'image/svg+xml'}[path.extname(file)];
  send(200, type || 'application/octet-stream', fs.readFileSync(file));
});

(async () => {
  await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
  const profile = fs.mkdtempSync(path.join(require('node:os').tmpdir(),'mw-shell-profile-'));
  const launch = () => chromium.launchPersistentContext(profile,{
    executablePath:process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    viewport:{width:375,height:812},hasTouch:true,isMobile:true,
  });
  let context = await launch();
  try {
    const origin = 'http://127.0.0.1:' + server.address().port;
    const page = await context.newPage();
    await page.goto(origin+'/m/more');
    // The first controllerchange already reloads the clean application.
    // A second navigation here can abort either install or the next update.
    await page.waitForFunction(() => navigator.serviceWorker.controller &&
      performance.getEntriesByType('navigation')[0]?.type === 'reload');
    await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible();
    deployed = current;
    await page.evaluate(() => localStorage.setItem('mw-upgrade-fixture','retained'));
    if (fs.readdirSync(path.join(current,'m')).some(name=>/^index\.[a-f0-9]+\.html$/.test(name))) {
      damageEntry = true;
      const state = await page.evaluate(async () => {
        const reg = await navigator.serviceWorker.ready;
        const result = new Promise(resolve => reg.addEventListener('updatefound',() => {
          const worker = reg.installing;
          worker.addEventListener('statechange',() => {
            if (worker.state === 'redundant' || worker.state === 'installed') resolve(worker.state);
          });
        }, {once:true}));
        await reg.update();
        return result;
      });
      assert.equal(state,'redundant','HTTP 200 containing the wrong HTML must not install');
      // Navigations are network-first. Exercise the actual offline fallback.
      await context.setOffline(true);
      await page.reload();
      await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible();
      const previousEntryScript = fs.readFileSync(path.join(previous,'m/index.html'),'utf8').match(/<script[^>]+src="([^"]+)"/)[1];
      assert.equal(
        await page.locator('script[type=module][src]').getAttribute('src'),
        previousEntryScript,
        'an invalid shell leaves the currently installed offline shell available',
      );
      await context.setOffline(false);
      damageEntry = false;
      const latestEntryScript = fs.readFileSync(path.join(current,'m/index.html'),'utf8').match(/<script[^>]+src="([^"]+)"/)[1];
      const updateState = await page.evaluate(async () => {
        document.body.insertAdjacentHTML('beforeend','<div data-mobile-dirty="true"></div>');
        const registration = await navigator.serviceWorker.ready;
        const installed = new Promise(resolve => registration.addEventListener('updatefound', () => {
          const worker = registration.installing;
          worker.addEventListener('statechange', () => {
            if (worker.state === 'activated' || worker.state === 'redundant') resolve(worker.state);
          });
        }, {once:true}));
        await registration.update();
        return installed;
      });
      assert.equal(updateState,'activated');
      const installedEntryScript = fs.readFileSync(path.join(previous,'m/index.html'),'utf8').match(/<script[^>]+src="([^"]+)"/)[1];
      assert.equal(
        await page.locator('script[type=module][src]').getAttribute('src'),
        installedEntryScript,
        'a dirty page keeps its current form when the shell updates',
      );
      await page.locator('[data-mobile-dirty="true"]').evaluate(element => element.remove());
      await page.reload();
      await expect.poll(
        () => page.locator('script[type=module][src]').getAttribute('src'),
        {timeout:15000},
      ).toBe(latestEntryScript);
      await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible();
      await context.setOffline(true);
      await page.reload();
      await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible();
      assert.equal(
        await page.locator('script[type=module][src]').getAttribute('src'),
        latestEntryScript,
        'the activated shell remains available offline',
      );
      await context.setOffline(false);
      await page.reload();
      await expect(page.getByRole('navigation',{name:'主导航'})).toBeVisible();
      const previousAssets = fs.readFileSync(path.join(previous,'m/index.html'),'utf8').match(/<script[^>]+src="([^"]+)"/)[1];
      assert.equal(
        await page.evaluate(async path => (await fetch(path)).status, previousAssets),
        200,
        'an open previous page can finish loading its cached shell assets after the worker updates',
      );
    }
    const entryScript = fs.readFileSync(path.join(current,'m/index.html'),'utf8').match(/<script[^>]+src="([^"]+)"/)[1];
    async function boots(p) {
      const script = await p.locator('script[type=module][src]').getAttribute('src');
      try {await expect(p.getByRole('navigation',{name:'主导航'})).toBeVisible({timeout:3500});}
      catch {return {script,mounted:false,missing:[...missing]};}
      return {script,mounted:true};
    }
    const updated = await boots(page);
    await context.close();
    context = await launch();
    const reopened = await context.newPage();
    await reopened.goto(origin+'/m/');
    const result = {updated, reopened:await boots(reopened)};
    assert.equal(await reopened.evaluate(()=>localStorage.getItem('mw-upgrade-fixture')),'retained');
    await context.setOffline(true);
    await reopened.reload();
    const offline = await boots(reopened);
    console.log(JSON.stringify({...result,offline}));
    assert.deepEqual(offline,{script:entryScript,mounted:true},'installed shell can still boot offline');
    assert.deepEqual(result, {updated:{script:entryScript,mounted:true},reopened:{script:entryScript,mounted:true}});
  } finally {await context.close();server.closeAllConnections();server.close();fs.rmSync(profile,{recursive:true,force:true});}
})().catch(error=>{console.error(error);process.exitCode=1;});
