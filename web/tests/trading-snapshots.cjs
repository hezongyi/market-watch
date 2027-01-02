// Pure store checks with a synthetic profile and asynchronous storage.
const assert = require("node:assert/strict");
const ts = require("typescript"),
  fs = require("node:fs");
const source = fs.readFileSync("src/mobile/trading/tradingSnapshots.ts", "utf8");
const out = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
});
const db = new Map(),
  api = {};
const cache = {
  profileActive: (p) => p.active,
  writeSnapshot: async (p, key, value) => db.set(p.id + key, structuredClone({ value })),
  readSnapshot: async (p, key) => db.get(p.id + key),
  dropSnapshot: async (p, key) => db.delete(p.id + key),
};
new Function("exports", "require", "document", "navigator", out.outputText)(
  api,
  (name) => (name === "../cache" ? cache : require(name)),
  { hidden: false },
  { onLine: true },
);
const Store = api.TradingSnapshotStore;
(async () => {
  const user = { id: "first", active: true };
  const store = new Store(user);
  await store.ready;
  let count = 0;
  const read = async () => ++count;
  assert.deepEqual(await Promise.all([store.request("one", read), store.request("one", read)]), [1, 1]);
  const old = store.request("old", read);
  store.invalidate();
  await assert.rejects(old, { name: "AbortError" });
  store.put("demo", 1, "active");
  store.put("live", 2, "live");
  store.put("bars", ["closed"], "chart");
  await new Promise((r) => setTimeout(r, 310));
  const restored = new Store(user),
    other = new Store({ id: "other", active: true });
  await Promise.all([restored.ready, other.ready]);
  assert.equal(restored.get("demo"), 1);
  assert.equal(restored.get("live"), undefined);
  assert.equal(other.get("demo"), undefined);
  assert(!restored.local("bars"));
  restored.invalidate();
  assert(!restored.recent("demo", 10000));
  assert(restored.recent("bars", 10000));
  restored.clear();
  assert.equal(restored.get("bars"), undefined);
  let n = 0,
    peak = 0,
    total = 0;
  const work = async () => {
    total++;
    peak = Math.max(peak, ++n);
    await Promise.resolve();
    n--;
  };
  for (let i = 0; i < 5; i++) await Promise.all(["a", "b", "c"].map((k) => store.preload(k, work)));
  assert.equal(peak, 2);
  assert.equal(total, 6);
  for (let i = 0; i < 110; i++) store.put(String(i), i);
  assert.equal(store.get("0"), undefined);
  assert.equal(store.get("109"), 109);
  user.active = false;
  assert.equal(store.get("109"), undefined);
  console.log("Snapshot isolation, persistence, bounded preload, eviction and late-read rejection passed");
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
