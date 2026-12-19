// Run from web/ with a built application, including the licensed chart resources.
// A new output directory prevents stale screenshots being mistaken for evidence.
const {spawn} = require('node:child_process');
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const [baseline, output] = process.argv.slice(2);
assert(baseline && output, 'Pass the approved baseline.json and a new output directory');
const keys = Object.keys(JSON.parse(fs.readFileSync(baseline, 'utf8')).frames);
assert.equal(keys.length, 420);
const root = path.resolve(output);
fs.mkdirSync(root);
const tasks = [
  ['plan', 'PLAN_UI_ONLY'],
  ['full'],
  ['overview', 'TRANSFER_ONLY', 'OVERVIEW_ONLY'],
  ['transfer', 'TRANSFER_ONLY'],
  ['amendment', 'AMENDMENT_ONLY'],
  ['batch', 'HANDOFF_ONLY'],
  ['pnl', 'PNL_ONLY'],
  ['chart', 'ARCHIVE_CHART_ONLY'],
  ['multi', 'TRANSFER_ONLY', 'OVERVIEW_ONLY', 'MULTI'],
  ['conflict', 'HANDOFF_ONLY', 'CONFLICT'],
  ['orderReview', 'ORDER_REVIEW'],
];
const env = Object.fromEntries(Object.entries(process.env)
  .filter(([key]) => !key.startsWith('MOBILE_') || key === 'MOBILE_TRADING_DIST'));
let index = 0;
async function worker() {
  while(index < tasks.length) {
    const [name,...options] = tasks[index++];
    console.log('Rendering', name);
    await new Promise((resolve,reject) => {
      const child = spawn(process.execPath, [path.join(__dirname,'mobile-trading.browser.cjs')], {
        stdio:'inherit',
        env:{...env, MOBILE_PARITY:'1', MOBILE_TRADING_OUTPUT:path.join(root,name),
          ...Object.fromEntries(options.map(key=>['MOBILE_'+key,'1']))},
      });
      child.once('error', reject);
      child.once('exit', code=>code===0 ? resolve() : reject(new Error(name+' failed with '+code)));
    });
  }
}
async function main() {
  await Promise.all([worker(),worker()]);
  const dest=path.join(root,'frames');
  fs.mkdirSync(dest);
  const sources={};
  for(const key of keys) {
    const file=key+'.png';
    const choices=tasks.map(([name])=>name).filter(name=>fs.existsSync(path.join(root,name,file)));
    assert(choices.length, 'Missing '+file);
    // Shared list/selection screens occur in multiple journeys. Use the primary
    // journey declared first, recording all alternatives for audit.
    sources[file]=choices;
    fs.copyFileSync(path.join(root,choices[0],file),path.join(dest,file),fs.constants.COPYFILE_EXCL);
  }
  assert.deepEqual(fs.readdirSync(dest).sort(),keys.map(k=>k+'.png').sort());
  fs.writeFileSync(path.join(root,'sources.json'),JSON.stringify(sources,null,2)+'\n');
  console.log('Captured',keys.length,'screens. Compare RGBA separately.');
}
main().catch(e=>{console.error(e);process.exitCode=1;});
