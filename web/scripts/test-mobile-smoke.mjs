import { spawnSync } from 'node:child_process';
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';

const root = path.resolve(process.env.MOBILE_SMOKE_OUTPUT || 'artifacts/mobile-smoke');
mkdirSync(root, { recursive: true });
const runs = [];
for (const [name, variable] of [
  ['login', 'MOBILE_LOGIN_OUTPUT'],
  ['data-workflow', 'MOBILE_DATA_OUTPUT'],
  ['symbol-search', 'MOBILE_SEARCH_OUTPUT'],
  ['more', 'MOBILE_MORE_OUTPUT'],
]) {
  const output = path.join(root, name);
  mkdirSync(output, { recursive: true });
  const started = Date.now();
  const result = spawnSync(process.execPath, [`tests/mobile-${name}.browser.cjs`], {
    env: { ...process.env, MOBILE_DATA_SKIP_PRIVATE_CHART: "1", [variable]: output },
    encoding: 'utf8',
    timeout: 300_000,
    maxBuffer: 10 * 1024 * 1024,
  });
  writeFileSync(path.join(output, 'run.log'), `${result.stdout || ''}\n${result.stderr || ''}\n${result.error || ''}`);
  const run = { name, status: result.status, signal: result.signal, duration_ms: Date.now() - started, output };
  runs.push(run);
  console.log(JSON.stringify(run));
  writeFileSync(path.join(root, 'results.json'), JSON.stringify(runs, null, 2));
  if (result.status !== 0 || result.error) {
    console.error(result.stderr || result.error || 'Mobile smoke failed');
    process.exit(1);
  }
}
