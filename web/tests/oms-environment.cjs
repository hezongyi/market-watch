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
