const assert=require("node:assert/strict"),fs=require("node:fs"),ts=require("typescript");
function load(name) {
  const target={};
  const js=ts.transpileModule(fs.readFileSync("src/mobile/"+name+".ts","utf8"),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText;
  new Function("exports","require",js)(target,()=>load("decimalMath"));
  return target;
}
const {watchTotals}=load("trading/watchMath");
const rows=["1.06250","1.06240","1.06230"].map((open_price,i)=>({ticket:String(i),symbol:"EURUSD",order_type:"sell",status:"position",open_price,lots:i===2?"0.04":"0.03",sl:i?"1.06500":"1.06250",tp:["1.06000","1.05900","1.05800"][i]}));
function check(input,expected){
  const t=watchTotals(input,5);
  assert.deepEqual([t.entry.value,t.sl.value,t.tp.value],expected);
  return t;
}
check(rows,["1.06239","1.06425","1.05890"]);
check([...rows.slice(0,2),{...rows[2],lots:"0.02"}],["1.06241","1.06406","1.05913"]);
assert.equal(check([...rows.slice(0,2),{...rows[2],tp:"0"}],["1.06239","1.06425","1.05950"]).tp.covered,"0.06");
assert.equal(watchTotals(rows.map((x,i)=>i===1?{...x,sl:"0"}:x),5).sl.missing,"0.03");
check(rows.map((x,i)=>({...x,status:"pending",open_price:i?"1.06250":"1.06270",sl:"1.06500",tp:"0"})),["1.06256","1.06500","—"]);
assert.equal(watchTotals([...rows,rows[0]],5),undefined);
console.log("R6 A14 arithmetic passed");
