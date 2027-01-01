const assert = require("node:assert/strict");
const ts = require("typescript");
const source = require("node:fs").readFileSync(
  require.resolve("../src/mobile/trading/lotAllocation.ts"),
  "utf8",
);
const helpers = {};
new Function(
  "exports",
  ts.transpileModule(source, {
    compilerOptions: {
      target: ts.ScriptTarget.ES2020,
      module: ts.ModuleKind.CommonJS,
    },
  }).outputText,
)(helpers);
const rule = { lot_min: "0.01", lot_step: "0.010000000", lot_max: "20" };
for (const [total, parts, want] of [
  ["0.01", "3", ["0.01"]],
  ["0.02", "3", ["0.01", "0.01"]],
  ["0.03", "3", ["0.01", "0.01", "0.01"]],
  ["0.08", "3", ["0.02", "0.03", "0.03"]],
  ["0.10", "3", ["0.03", "0.03", "0.04"]],
  ["0.10", "4", ["0.02", "0.02", "0.03", "0.03"]],
  ["0.10", "1", ["0.10"]],
  ["0.10", "10", Array(10).fill("0.01")],
  ["0.101", "3", []],
  ["0", "3", []],
])
  assert.deepEqual(helpers.splitLots(total, parts, rule), want);
for (const parts of ["", "01", "-1", "0", "1.5", "11"])
  assert.equal(helpers.validParts(parts), false);
assert.deepEqual(
  helpers.splitLots("0.10", "3", { ...rule, lot_min: "0.035" }),
  ["0.05", "0.05"],
);
assert.deepEqual(
  helpers.splitLots("0.10", "3", { ...rule, lot_max: "0.03" }),
  [],
);
