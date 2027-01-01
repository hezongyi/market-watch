const { build } = require("esbuild");
const assert = require("node:assert/strict");
const vm = require("node:vm");
const fs = require("node:fs");
async function tests() {
  const result = await build({
    stdin: {
      contents: `
 export * from "./src/mobile/light/model"
 export * from "./src/mobile/light/readouts"
 export * from "./src/mobile/trading/chartDraft"
 export {tradeItems} from "./src/mobile/light/Trading"
 export {trendAt} from "./src/mobile/trading/PlanCandleChart"
 `,
      resolveDir: process.cwd(),
    },
    platform: "node",
    bundle: true,
    write: false,
    format: "cjs",
    plugins: [
      {
        name: "read-fixture",
        setup(b) {
          b.onResolve({ filter: /\/planBars$/ }, () => ({
            path: "bars",
            namespace: "fixture",
          }));
          b.onLoad({ filter: /.*/, namespace: "fixture" }, () => ({
            contents:
              "export const readBarsWith=async()=>globalThis.fixtureRows; export const readBars=async()=>globalThis.fixtureRows; export const useEntryBars=()=>{}",
          }));
        },
      },
    ],
  });
  const mod = {};
  new Function(
    "module",
    "require",
    "location",
    "addEventListener",
    result.outputFiles[0].text,
  )(mod, require, new URL("http://localhost"), () => {});
  const {
    source,
    checkPage,
    checkedBars,
    mergeBars,
    binding,
    stamp,
    validDrawing,
    anchored,
    trendAt,
    verifyChartIntent,
    tradeItems,
  } = mod.exports;
  const src = { composite_id: "fixture", revision_id: "r1", calendar: "ny17" };
  const row = (start, end, close = "100") => ({
    start,
    end,
    open: "99",
    high: "105",
    low: "98",
    close,
    source_confirmed: true,
    time_closed: true,
  });
  const hour = 3600000,
    friday = Date.UTC(2026, 2, 6, 18),
    sunday = Date.UTC(2026, 2, 8, 21);
  const bars = [
    row(friday, friday + 4 * hour),
    row(sunday, sunday + 4 * hour),
    row(sunday + 4 * hour, sunday + 8 * hour),
  ];
  const { volumeLabel, studyReadout, studyDigits } = mod.exports;
  assert.equal(
    volumeLabel({ volume_kind: "price_count", volume_unit: "quotes" }),
    "报价次数",
  );
  assert.equal(volumeLabel({ volume_kind: "tick_count" }), "价格变动次数");
  assert.equal(
    volumeLabel({ volume_kind: "base", volume_unit: "BTC" }),
    "成交量 · BTC",
  );
  assert.equal(volumeLabel({}), "来源量");
  assert.equal(studyDigits("RSI", 5), 2);
  const band = {
    study: { name: "BBANDS" },
    meta: { series: ["upper", "middle", "lower"].map((key) => ({ key })) },
    offsets: {},
    rows: [{ time: friday, values: [102, null, 98] }],
  };
  assert.equal(
    studyReadout(band, bars, bars[0], 2),
    "上轨 102.00  ·  下轨 98.00",
  );
  assert.equal(studyReadout(band, bars, bars[1], 2), "—");
  const page = {
    ...src,
    basis: "bid",
    input_revision: 1,
    series_kind: "composite",
    timeframe: "H4",
    bars,
  };
  const q = source("MWC:fixture", "H4");
  checkPage(q, page);
  for (const mismatch of [
    { basis: "ask" },
    { revision_id: "r2" },
    { timeframe: "D1" },
    { series_kind: "managed" },
    { calendar: "utc0" },
    { input_revision: 2 },
    { composite_id: "other" },
  ])
    assert.throws(() => checkPage(q, { ...page, ...mismatch }, page));
  assert.throws(() => checkedBars([...bars, bars[0]]));
  assert.throws(() => checkedBars([{ ...bars[0], high: "90" }]));
  const older = [row(friday - hour, friday), bars[0]];
  const points = bars.slice(0, 2).map((b, i) => ({
    start: b.start,
    field: "price",
    price: i ? "103.00" : "99.00",
  }));
  const drawing = {
    points,
    original: bars.slice(0, 2).map(stamp),
    binding: binding(page),
  };
  const extended = mergeBars(bars, older, true);
  assert.equal(extended.length, 4);
  assert.equal(anchored(bars, sunday - hour), -1);
  assert.equal(trendAt(bars, points, 2), 107);
  assert.equal(trendAt(extended, points, 3), 107);
  assert(validDrawing(drawing, { ...page, bars: extended }));
  assert(
    !validDrawing(drawing, {
      ...page,
      bars: mergeBars(bars, [{ ...bars[0], close: "99" }]),
    }),
  );
  assert(!validDrawing(drawing, { ...page, revision_id: "r2" }));
  const account = {
    id: "a",
    identity: { environment: "demo" },
    exit_sources: { EURUSD: src },
    snapshot: {
      instruments: [{ symbol: "EURUSD", version: "v", tick_size: "0.01" }],
    },
  };
  const intent = {
    token: "1",
    accountId: "a",
    source: src,
    symbol: "EURUSD",
    frame: "H4",
    basis: "bid",
    contract: "v",
    tick: "0.01",
    side: "buy",
    bars: bars.slice(0, 2),
    points,
  };
  const verify = (d) =>
    verifyChartIntent(
      account,
      { ...intent, ...d },
      new AbortController().signal,
    );
  globalThis.fixtureRows = bars;
  assert.deepEqual((await verify({})).points, points);
  assert.equal(
    (await verify({ bars: [bars[0]], points: [points[0]] })).target,
    "99.00",
  );
  for (const mismatch of [
    { accountId: "b" },
    { basis: "ask" },
    { tick: "0.1" },
    { source: { ...src, calendar: "utc0" } },
    { source: { ...src, revision_id: "r2" } },
    { source: { ...src, composite_id: "mt4-btc:demo" } },
    { frame: "M5" },
    { bars: [bars[1], bars[0]] },
    { points: [points[0], { ...points[1], price: "103.001" }] },
  ])
    await assert.rejects(verify(mismatch));
  for (const bad of [
    { time_closed: false },
    { session_conflict: true },
    { source_confirmed: false },
    { low: "97" },
  ]) {
    globalThis.fixtureRows = [{ ...bars[0], ...bad }, bars[1]];
    await assert.rejects(verify({}));
  }
  delete globalThis.fixtureRows;
  const buy = {
    order_type: "buy",
    status: "position",
    symbol: "EURUSD",
    lots: "0.10",
    open_price: "100",
    ticket: "1",
    sl: "98",
    tp: "104",
  };
  const orders = [
    buy,
    { ...buy, ticket: "2", lots: "0.30", open_price: "102" },
    { ...buy, ticket: "3", order_type: "sell" },
    { ...buy, ticket: "4", status: "pending" },
    { ...buy, ticket: "5", status: "cancelled" },
  ];
  const plan = {
    id: "a",
    workflow: {
      group: "watching",
      next: [
        { module: "exit", trigger_price: "105", count: 2 },
        { module: "add", condition: { kind: "R" }, count: 1 },
      ],
    },
    approved_spec: { steps: [{ intent: { symbol: "EURUSD" } }] },
  };
  const items = tradeItems(
    orders,
    [plan, { ...plan, workflow: { group: "ended" } }],
    "EURUSD",
    src,
    "H4",
    Date.now(),
  );
  assert.equal(
    items.find((i) => i.label === "多均价").price.toFixed(2),
    "101.50",
  );
  assert.equal(items.filter((i) => i.label === "券商止损").length, 4);
  assert.equal(items.filter((i) => i.plan).length, 2);
  assert.equal(items.find((i) => i.label === "计划加仓").price, undefined);
  const context = vm.createContext({ queueMicrotask });
  vm.runInContext(
    fs.readFileSync("../advanced-host/indicator-coordinator.js", "utf8"),
    context,
  );
  const batches = [];
  const read = context.chartIndicatorReadBatch(async (_s, _r, query) => {
    batches.push(query);
    return { input_revision: 1, indicators: query.indicators };
  });
  const run = (reader, spec, id) =>
    reader(
      "x",
      "H4",
      { indicators: [spec], _indicatorConsumer: { spec, id } },
      () => true,
    );
  const spec = (i) => ({ name: "SMA", params: { period: i } });
  await Promise.all(
    Array.from({ length: 85 }, (_, i) => run(read, spec(i < 13 ? i : 0), i)),
  );
  assert.deepEqual(
    batches.map((b) => b.indicators.length),
    [12, 12, 1],
  );
  assert(batches.every((b) => b.indicator_consumers.length <= 64));
  await assert.rejects(run(read, { name: "x".repeat(20001) }, 1));
  let rev = 0;
  const changing = context.chartIndicatorReadBatch(async () => ({
    input_revision: ++rev,
  }));
  await assert.rejects(
    Promise.all(
      Array.from({ length: 13 }, (_, i) => run(changing, spec(i), i)),
    ),
  );
  console.log(
    "Light chart identities, anchors, order layers, draft validation and shared batching passed",
  );
}
tests().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
