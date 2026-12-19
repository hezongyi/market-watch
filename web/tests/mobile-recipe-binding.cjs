// Verify symbolic template rebinding without a browser or broker.
const assert = require('node:assert/strict');
const ts = require('typescript');
const vm = require('node:vm');
const fs = require('node:fs');
const source = fs.readFileSync('src/mobile/trading/recipeBinding.ts', 'utf8');
const api = {};
vm.runInNewContext(ts.transpileModule(source, {compilerOptions:{
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022,
}}).outputText, {exports: api, require(name){
  if(name === './ScaleInRules') return {emptyScale:{threshold:'',unit:'r',lots:'',stop:'',limit:'',deadline:'',
    closeR:'',exitMode:'all',sizing:'fixed_lots_v1',protection:true}};
  throw new Error('unexpected import ' + name);
}});

const addRecipe={template_id:'add-1',version:1,name:'单加仓',body:{slots:['holding1'],steps:[
  {id:'rule1',module:'add',trigger:'holding1',requires_break_even:true,
   intent:{action:'open',order_type:'sell',sizing:'fixed_lots_v1'},
   condition:{kind:'at_or_below',source:'mt4_exit_v1'}}]}};
assert.equal(api.templateNeedsBinding(addRecipe),true);
assert.equal(api.bindRecipe(addRecipe), '请选择加仓目标持仓');
const addBound=api.bindRecipe(addRecipe,undefined,{holding1:'12345678'});
assert.equal(addBound.addTarget,'12345678');
assert.equal(addBound.scale.unit,'price');
assert.equal(addBound.scale.protection,true);
assert.equal(addBound.scale.sizing,'fixed_lots_v1');

const crossRecipe={template_id:'cross-1',version:1,name:'跨目标',body:{slots:['holding1','holding2'],steps:[
  {id:'rule1',module:'protection',intent:{action:'modify',position_step:'holding1',sl_policy:'entry_break_even_v1'},
   condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1'}},
  {id:'rule2',module:'exit',intent:{action:'close',position_step:'holding2',original_fraction:'0.5'},
   condition:{kind:'at_or_below',source:'mt4_exit_v1'}}]}};
assert.equal(api.templateNeedsBinding(crossRecipe),true);
assert.equal(api.bindRecipe(crossRecipe,undefined,{holding1:'11'}), '请选择目标持仓');
const crossBound=api.bindRecipe(crossRecipe,undefined,{holding1:'11',holding2:'22'});
assert.equal(JSON.stringify(crossBound.rules.map(r=>[r.action,r.targetTicket,r.unit,r.value])),
  JSON.stringify([['be','11','r','1'],['part','22','below','']]));

const wholeRecipe={template_id:'whole',version:2,name:'整份',body:{slots:[],steps:[
  {id:'r1',module:'entry',intent:{action:'open',order_type:'buy'},condition:{kind:'immediate'}},
  {id:'r2',module:'protection',after:'r1',intent:{action:'modify',position_step:'r1',sl_policy:'entry_break_even_v1'},
   condition:{kind:'at_or_above',source:'mt4_r_v1',threshold:'1'}},
  {id:'r3',module:'exit',intent:{action:'close',position_step:'r1',original_fraction:'0.5'},
   condition:{kind:'at_or_below',source:'mt4_exit_v1',threshold:'1.1'}}]}};
assert.equal(api.templateNeedsBinding(wholeRecipe),false);
const wholeBound=api.bindRecipe(wholeRecipe,'buy');
assert.equal(wholeBound.entry,true);
assert.equal(wholeBound.rules.map(r=>r.action).join(','),'be,part');
console.log('Single add, cross-target and whole plan template binding passed.');
