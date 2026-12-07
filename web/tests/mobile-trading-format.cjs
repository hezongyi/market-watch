const assert=require('node:assert/strict'),fs=require('node:fs'),ts=require('typescript'),vm=require('node:vm');
const exportsObject={};
vm.runInNewContext(ts.transpileModule(fs.readFileSync('src/mobile/trading/format.ts','utf8'),{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText,{exports:exportsObject,BigInt});
const {money,price}=exportsObject;
for(const [raw,expected] of [['10000.0000000000','10,000.00'],['0','0.00'],['-0.004','0.00'],['-0.005','−0.01'],['1.005','1.01'],['999999999999999999.995','1,000,000,000,000,000,000.00'],['123.4549999999','123.45']])assert.equal(money(raw),expected);
assert.equal(money(undefined),'尚未同步');assert.equal(money('NaN'),'未知');
for(const [raw,expected] of [['0.8521200000','0.85212'],['1.0000000000','1'],['0.0000100000','0.00001'],['12','12'],['0','0']])assert.equal(price(raw),expected);
console.log('Trading presentation: exact decimal rounding, large native balances, missing values and unrounded quote digits passed.');
