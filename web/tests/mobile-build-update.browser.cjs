// Ubuntu acceptance: serve two actual builds without changing an open document.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const { chromium, expect } = require('@playwright/test');
const oldDist = path.resolve(process.env.MOBILE_OLD_DIST);
const newDist = path.resolve(process.env.MOBILE_NEW_DIST);
const oldBuild = JSON.parse(fs.readFileSync(path.join(oldDist, 'build-info.json')));
const newBuild = JSON.parse(fs.readFileSync(path.join(newDist, 'build-info.json')));
assert.notDeepEqual(oldBuild, newBuild, 'acceptance requires two distinct actual artifacts');
let dist = oldDist;
const streams = new Set();
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://fixture');
  const json = value => { res.writeHead(200, { 'Content-Type': 'application/json' }); res.end(JSON.stringify(value)); };
  if (url.pathname === '/api/session') return json({ csrf: 'fixture', subject: 'fixture' });
  if (url.pathname === '/api/health') return json({ build: newBuild });
  if (url.pathname === '/api/advanced-charts/preferences') return json([]);
  if (url.pathname === '/api/charts/stream/events') {
    streams.add(res); res.writeHead(200, { 'Content-Type': 'text/event-stream' }); res.write('event: heartbeat\ndata: {}\n\n');
    req.on('close', () => streams.delete(res)); return;
  }
  if (url.pathname.startsWith('/api/')) return json({ events: [], items: [], after: null });
  let file = path.join(dist, decodeURIComponent(url.pathname));
  if (fs.existsSync(file) && fs.statSync(file).isDirectory()) file = path.join(file, 'index.html');
  if (!fs.existsSync(file) && url.pathname.startsWith('/m/')) file = path.join(dist, 'm/index.html');
  if (!file.startsWith(dist + path.sep) || !fs.existsSync(file)) { res.writeHead(404); return res.end(); }
  res.writeHead(200, { 'Content-Type': { '.js': 'application/javascript', '.css': 'text/css', '.html': 'text/html', '.json': 'application/json', '.svg': 'image/svg+xml' }[path.extname(file)] || 'application/octet-stream', 'Cache-Control': 'no-store' });
  res.end(fs.readFileSync(file));
});
(async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const browser = await chromium.launch({ executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE || undefined });
  const context = await browser.newContext({ viewport: { width: 375, height: 812 }, serviceWorkers: 'block' });
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const dialog = () => page.getByRole('dialog').last();
  const openAbout = async () => {
    await page.getByRole('button', { name: /关于守望/ }).click();
    await dialog().getByRole('button', { name: '运行环境', exact: true }).click();
  };
  const close = async () => { await dialog().getByRole('button', { name: '关闭', exact: true }).click(); await expect(page.getByRole('dialog')).toHaveCount(0); };
  try {
    await page.goto(`http://127.0.0.1:${server.address().port}/m/more`);
    await openAbout();
    const webTime = () => dialog().getByText(oldBuild.built_at, { exact: true });
    await expect(webTime()).toBeVisible();
    dist = newDist;
    await close();
    await page.getByRole('button', { name: /检查更新/ }).click();
    await expect(dialog()).toContainText('可用网页更新');
    await close(); await openAbout();
    await expect(webTime()).toBeVisible();
    assert.equal(await dialog().getByText(newBuild.built_at, { exact: true }).count(), 1, 'only API uses the new build time before navigation');
    await close();
    await page.reload(); await openAbout();
    await expect(dialog().getByText(oldBuild.built_at, { exact: true })).toHaveCount(0);
    assert.equal(await dialog().getByText(newBuild.built_at, { exact: true }).count(), 2, 'new document and API now identify the new build');
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({ passed: true, oldBuild, newBuild, same_sha: oldBuild.source_sha === newBuild.source_sha, open_document_kept_old_build: true, navigation_adopted_new_build: true }));
  } finally {
    for (const response of streams) response.end();
    await context.close(); await browser.close(); server.closeAllConnections(); await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
