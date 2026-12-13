const assert = require('node:assert/strict'), fs = require('node:fs'), ts = require('typescript'), vm = require('node:vm');
function load(file) { const exports = {}; vm.runInNewContext(ts.transpileModule(fs.readFileSync(file, 'utf8'), { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 } }).outputText, { exports, BigInt }); return exports; }
const { decimalUnits, fixedUnits } = load('src/mobile/decimalMath.ts');
for (const [value, precision, expected] of [['1.23',4,12300n],['0.0000000001',10,1n],['200',2,20000n]])
 assert.equal(decimalUnits(value,precision),expected);
for (const [value, precision, expected] of [[12300n,4,'1.2300'],[1n,10,'0.0000000001'],[20000n,2,'200.00']])
 assert.equal(fixedUnits(value,precision),expected);
for (const value of ['-1.00','1.234','abc','1.']) assert.equal(decimalUnits(value,2),undefined);
console.log('decimal math: exact conversion and formatting boundaries passed');
