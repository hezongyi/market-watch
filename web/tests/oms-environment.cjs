// Check the import boundary, not independent copies of a screenshot baseline.
const ts=require("typescript"),fs=require("node:fs"),assert=require("node:assert/strict");
const root="src/mobile/";
const read=path=>fs.readFileSync(root+path,"utf8");
for(const dir of ["trading","simulation"]){
 for(const name of fs.readdirSync(root+dir)){
  if(!/\.tsx?$/.test(name))continue;
  const file=dir+"/"+name,src=read(file);
  const ast=ts.createSourceFile(file,src,ts.ScriptTarget.Latest,true);
  for(const node of ast.statements){
   if(!ts.isImportDeclaration(node)||node.importClause?.isTypeOnly)continue;
   const imports=node.importClause?.namedBindings?.elements||[];
   for(const item of imports){
    if(item.isTypeOnly)continue;
    const value=(item.propertyName??item.name).text;
    if(["api","trading","readBars"].includes(value)){
     assert(["trading/environment.ts","trading/trading.ts","trading/barsReader.ts","simulation/client.ts","simulation/SimulationPage.tsx","trading/chartDraft.ts"].includes(file),file+" must inject "+value);
    }
   }
  }
  if(dir==="simulation")assert(!/\bfetch\s*\(|\bDate\.now\s*=|\bXMLHttpRequest/.test(src),file);
 }
}
for(const file of ["MobileApp.tsx","simulation/SimulationPage.tsx","simulation/PracticePage.tsx"]){
 assert.match(read(file),/import TradingPage from ["']\.{1,2}\/trading\/TradingPage["']/);
 assert.match(read(file),/<TradingPage\b/);
}
assert(!read("simulation/simulation.css").match(/\.mobile-trading|\.oms-|\.trading-/));
console.log("Shared TradingPage and scoped trading transports verified");
const sandbox = read("simulation/client.ts");
assert.match(sandbox,/createTrading\(this.transport, this.transport, this.planAction\)/);
assert.doesNotMatch(sandbox,/approve-and-start|\/trading\/(preview-entry|approve|control|commands|entry-stop|trend-preview)|operations\[url\]/);
assert.match(sandbox,/account_id !== this.account/);
assert.match(sandbox,/this.action\(name, params\)/);

// Exercise the actual factories with a transport that cannot reach a real endpoint.
function loadModule(file, dependencies) {
  const {outputText} = ts.transpileModule(read(file), {
    compilerOptions: {module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022}
  });
  const values = {};
  new Function("exports", "require", outputText)(values, name => dependencies[name] ?? {});
  return values;
}
async function checkOperations() {
  const unexpected = async () => { throw Error("Unexpected network request"); };
  const trading = loadModule("trading/trading.ts", {
    "../../api": {api: unexpected},
    "./opening": {pendingSide: {}},
    "./tradingSnapshots": {TradingSnapshotStore: class {}}
  });
  const {SimulationClient} = loadModule("simulation/client.ts", {
    "../../api": {api: unexpected},
    "../trading/trading": trading,
    "../trading/barsReader": {readBarsWith: unexpected}
  });
  const session = new SimulationClient("sample", () => {});
  session.view = {state: {}, version: 1};
  const calls = [];
  session.action = async (name, params) => {
    assert(!("account_id" in params));
    calls.push([name, params.plan_id]);
    return {result: {id: params.plan_id}};
  };
  const account = session.account, p = {id: "P/1", version: 1, digest: "v1"};
  await session.trading.save({account_id: account, plan_id: p.id});
  await session.trading.previewEntry(account, p.id);
  await session.session.approveAndStart(account, p, {expires: 1, token: "x"});
  await session.trading.review(account, p.id);
  await session.trading.apply(account, p, "review", "key");
  await session.trading.workflowControl(account, p, "pause", "key2");
  await assert.rejects(session.trading.review("other", p.id), /跨账户/);
  await assert.rejects(session.transport("/trading/control", {account_id: account}), /不可用/);
  session.closed = true;
  await assert.rejects(session.trading.review(account, p.id), /断开/);
  assert.deepEqual(calls, ["save","preview","activate","review","apply","control"].map(name => [name,p.id]));
}
checkOperations().catch(error => { console.error(error); process.exitCode = 1; });
