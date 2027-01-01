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
const {watchAdjustment}=load("trading/watchAdjustment");
const plan={watch_protection:true,id:"test",approved_version:1,
  approved_spec:{title:"test",max_account_risk_usd:"20",steps:[{module:"entry",intent:{symbol:"EURUSD",rule_version:"v1",max_spread:"0.0003",max_deviation:"0.0002",max_loss_usd:"10"}}]},
  broker_review:{complete:true,orders:rows},
  managed_positions:rows.map(o=>({ticket:o.ticket,manager_plan_id:"test",manager_version:1,position_id:"p"+o.ticket}))};
const all=watchAdjustment(plan,"1.06100","1.05800");
assert.equal(all.steps.length,6);
assert.ok(all.steps.every(s=>s.intent.action==="modify" && !s.intent.sl));
assert.equal(all.steps[0].condition.kind,"at_or_below");
const mixed={...plan,broker_review:{complete:true,orders:[rows[0],...rows.slice(1).map(o=>({...o,status:"pending"}))]},managed_positions:plan.managed_positions.slice(0,1)};
assert.deepEqual(watchAdjustment(mixed,"","1.05800").positions,{p0:"p0"});
assert.throws(()=>watchAdjustment({...mixed,managed_positions:plan.managed_positions},"","1.05800"));
assert.throws(()=>watchAdjustment({...plan,approved_version:2},"1.06100",""));
console.log("R6 watch protection scope passed");
const withGuard={...plan,approved_spec:{...plan.approved_spec,entry_policy:{mode:'touch_v1'},steps:[
  ...plan.approved_spec.steps,{intent:{sl_policy:'entry_break_even_v1'},condition:{threshold:'1.06100'}}]},
  watch_scope:{version:2,spec:{positions:{p0:"p0"},steps:[]}}};
const retained=watchAdjustment(withGuard,"","1.05800");
assert.deepEqual(retained.steps.filter(s=>s.intent.sl_policy).map(s=>s.intent.position_step),["p1","p2"]);
