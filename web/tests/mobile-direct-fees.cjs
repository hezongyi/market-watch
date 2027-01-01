const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const ts = require("typescript");
function moduleUnderTest(name) {
  const source = fs.readFileSync("src/mobile/trading/" + name + ".ts", "utf8");
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS,
      target: ts.ScriptTarget.ES2022,
    },
  });
  const exports = {};
  vm.runInNewContext(outputText, { exports, require: moduleUnderTest });
  return exports;
}
const { sizeOrder } = moduleUnderTest("directOpenSizing");
const rule = {
  symbol: "EURUSD",
  trade_allowed: true,
  lot_step: "0.01",
  lot_min: "0.01",
  lot_max: "5",
  tick_size: "0.00001",
  tick_value: "1",
  stop_distance: "0",
  freeze_distance: "0",
  margin_per_lot: "100",
};
const info = {
  account_risk_usd: "50",
  current_risk_usd: "0",
  remaining_slots: 3,
  fees: { EURUSD: { minimum: "3", per_lot: "0" } },
};
const state = {
  limits: { EURUSD: { deviation: "0.00020" } },
  snapshot: {
    instruments: [rule],
    quotes: { EURUSD: { ask: "1.10010", bid: "1.10000" } },
    free_margin: "1000",
  },
  direct_entry: info,
};
const order = {
  state,
  symbol: "EURUSD",
  currency: "USD",
  side: "buy",
  sl: "1.09700",
  tp: "",
  risk: "40",
  parts: "3",
  now: 10000,
};
let estimate = sizeOrder(order).estimate;
assert.equal(estimate.lots, "0.09");
assert.equal(estimate.commission, 9);
assert.equal(estimate.risk.toFixed(2), "38.70");
assert.equal(sizeOrder({ ...order, parts: "1" }).estimate.lots, "0.11");
info.remaining_slots = 2;
assert.match(sizeOrder(order).error, /容量/);
info.remaining_slots = 3;
rule.lot_min = "0.05";
estimate = sizeOrder(order).estimate;
assert.equal(estimate.lots, "0.10");
assert.equal(estimate.commission, 6);
state.snapshot.usd_chf_quote = { observed_at: 9000, bid: "0.8", ask: "0.81" };
estimate = sizeOrder({ ...order, currency: "CHF" }).estimate;
assert.equal(estimate.lots, "0.08");
assert.equal(estimate.commission, 3.75);
