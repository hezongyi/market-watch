const assert = require("node:assert/strict");
const { buildSync } = require("esbuild");
const vm = require("node:vm");
function load(file, name) {
  const code = buildSync({
    entryPoints: [file],
    bundle: true,
    write: false,
    format: "iife",
    globalName: name,
  }).outputFiles[0].text;
  const ctx = vm.createContext({
    Intl,
    Date,
    console,
    AbortController,
    AbortSignal,
    URLSearchParams,
    EventTarget,
    Event,
  });
  vm.runInContext(code, ctx);
  return ctx[name];
}
const p = load("src/mobile/alertDistance.ts", "Prices"),
  t = load("src/mobile/displayTime.ts", "Time");
const config = {
  condition: {
    relation: "cross_up",
    left: { kind: "price" },
    right: { kind: "constant", value: "1.09600" },
  },
};
assert.equal(p.rulePrice("1.1", 5), "1.10000");
assert.equal(p.rulePrice("147.25", 3), "147.250");
assert.equal(p.rulePrice("3558.428", 3), "3,558.428");
assert.equal(p.rulePrice("190.5", 2), "190.50");
assert.equal(p.rulePrice("0.00000001", 8), "0.00000001");
assert.equal(p.rulePrice(null, 5), "—");
assert.equal(p.alertDistance(config, "1.09544", 5), "低于目标 0.00056");
assert.equal(p.alertDistance(config, "1.09600", 5), "位于目标价");
assert.equal(p.alertDistance(config, "1.09600001", 5), "高于目标 <0.00001");
assert.equal(p.priceDelta("1.00001", "1.00000").difference, 0.00001);
const range = {
  condition: {
    relation: "exit",
    left: { kind: "price" },
    lower: "100",
    upper: "110",
  },
};
assert.equal(p.alertDistance(range, "101", 2), "区间内 · 距下沿 1.00");
assert.equal(p.alertDistance(range, "111", 2), "区间外 · 高于上沿 1.00");
assert.equal(
  p.alertDistance(
    { ...range, condition: { ...range.condition, relation: "break_upper" } },
    "101",
    2,
  ),
  "区间内 · 距上沿 9.00",
);
assert.equal(
  p.alertDistance(
    {
      condition: {
        left: { kind: "indicator" },
        right: { kind: "constant", value: "50" },
        relation: "above",
      },
    },
    "1.1",
    5,
  ),
  "",
);
t.setDisplayZone("Asia/Shanghai");
const at = Date.parse("2026-01-01T23:30:12.123Z");
assert.equal(t.displayTime(at), "2026-01-02 07:30:12 UTC+8");
t.setDisplayZone("America/New_York");
assert.equal(t.displayTime(at), "2026-01-01 18:30:12 UTC-5");
assert.equal(
  t.displayTime(Date.parse("2026-07-01T23:30:12.123Z")),
  "2026-07-01 19:30:12 UTC-4",
);
assert.equal(at, Date.parse("2026-01-01T23:30:12.123Z"));
console.log(
  "mobile alert precision, distance and presentation timezone passed",
);

const q = load("src/mobile/useAlertQuotes.ts", "Quotes");
const now = Date.now(),
  identity = { source: "oanda", basis: "bid" };
const bid = {
  n: "MWC:test",
  s: "ok",
  v: {
    lp: 1.2,
    price_type: "sampled_bid",
    quote_ready: true,
    fetch_status: "ok",
    quote_time: now,
    read_at: now,
    source_identity: identity,
  },
  snapshot: { price: "1.20000", observed_at: now, source_identity: identity },
};
assert.equal(q.quoteFresh(bid, true, now), true);
const candle = {
  ...bid,
  v: { ...bid.v, quote_ready: false, price_type: "sampled_candle_close" },
  snapshot: { ...bid.snapshot, candle_ready: true },
};
assert.equal(
  q.quoteFresh(candle, true, now),
  true,
  "REST candle readiness differs from bid readiness",
);
assert.equal(
  q.quoteFresh(
    {
      ...bid,
      v: { ...bid.v, lp: null },
      snapshot: { ...bid.snapshot, price: null },
    },
    true,
    now,
  ),
  false,
);
const degraded = {
  ...bid,
  v: {
    ...bid.v,
    lp: 1.1,
    price_type: "confirmed_m1_close",
    quote_ready: false,
    read_at: now + 1,
  },
  snapshot: { ...bid.snapshot, price: "1.10000", observed_at: now - 60000 },
};
const merged = q.mergeRuleQuote(bid, degraded);
assert.equal(
  merged.snapshot.price,
  "1.20000",
  "degradation retains last more recent price",
);
assert.equal(
  q.quoteFresh(merged, true, now + 1),
  false,
  "degradation immediately removes distance",
);
assert.equal(
  q.mergeRuleQuote(bid, { ...bid, v: { ...bid.v, read_at: now - 1 } }),
  bid,
  "older HTTP read cannot replace stream",
);
console.log("quote price ordering, degradation and candle readiness passed");
