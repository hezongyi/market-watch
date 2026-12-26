const { run } = require("./chart-fixture.cjs");
const { expect } = require("@playwright/test");
const assert = require("node:assert/strict");
run(async ({ hooks, create, seed, base, errors }) => {
  const p = await create();
  const reads = [],
    released = [];
  const button = (name) => p.getByRole("button", { name, exact: true });
  const tap = (name) => button(name).click();
  const values = p.locator(".lc-values");
  hooks.catalog.MACD = {
    ...hooks.catalog.SMA,
    label: "MACD",
    pane: "sub",
    series: ["macd", "signal", "histogram"].map((key) => ({
      key,
      type: key === "histogram" ? "histogram" : "line",
    })),
  };
  hooks.handle = async (path, q, json) => {
    if (path.endsWith("/indicator-demands/release")) {
      released.push(...q.consumers);
      json({ ok: true });
      return true;
    }
    if (path != "/api/charts/data") return false;
    const bars = hooks.bars(q.timeframe).map((b, i) => ({ ...b, volume: i }));
    if (q.indicators?.length) reads.push(q);
    json({
      ...hooks.source,
      symbol: "EURUSD",
      basis: "bid",
      timeframe: q.timeframe,
      bars,
      volume_kind: "price_count",
      volume_unit: "quotes",
      has_more: false,
      input_revision: 1,
      as_of: Date.now(),
      indicators: (q.indicators || []).map((spec) => ({
        ...spec,
        series: hooks.catalog[spec.name].series.map(({ key }, i) => ({
          key,
          values: bars.map((b) => ({ time: b.start, value: (i + 1) / 1000 })),
        })),
      })),
    });
    return true;
  };
  await seed(p);
  await p.goto(base + "/m/chart");
  await expect(p.locator(".lc-quotes")).toHaveAttribute("data-stale", "false");
  await tap("指标");
  await expect(p.getByText("报价次数", { exact: true })).toBeVisible();
  await tap("添加 SMA");
  await expect(values).toContainText("SMA 0.00");
  const first = reads[0].indicator_consumers[0].id;
  await tap("指标");
  await tap("添加 SMA");
  await expect(values.locator("button")).toHaveCount(2);
  await tap("指标");
  await tap("添加 MACD");
  await expect(values).toContainText(/DIF 0.001.*DEA 0.002.*柱 0.003/);
  assert.equal(reads.length, 2);
  assert.equal(reads[1].indicators.length, 1);
  assert.equal(released.length, 0);
  await tap("指标");
  await button("折叠副图").click();
  await button("删除指标").first().click();
  await expect(button("删除指标")).toHaveCount(2);
  assert.equal(released.length, 0);
  await button("删除指标").first().click();
  await expect.poll(() => released.length).toBe(1);
  assert.equal(released[0].id, first);
  await p.evaluate(() =>
    dispatchEvent(new Event("mw-mobile-back", { cancelable: true })),
  );
  const sub = hooks.subs.findLast((s) => s.kind === "bars");
  const tail = hooks.bars("H1").at(-1);
  const tick = (i) =>
    hooks.streams
      .at(-1)
      .write(
        "data: " +
          JSON.stringify({
            listener: sub.listener,
            generation: sub.generation,
            sequence: i,
            as_of: Date.now(),
            result_epoch: 1,
            type: "bars",
            bars: [{ ...tail, high: "110", close: (102 + i / 100).toFixed(2) }],
          }) +
          "\n\n",
      );
  const start = Date.now();
  for (let i = 1; i <= 48; i++) {
    tick(i);
    await p.waitForTimeout(4);
  }
  await expect(p.locator(".lc-quotes")).toContainText("102.48");
  await expect(values).toContainText("DIF");
  assert(reads.length < 18);
  assert(
    reads
      .slice(2)
      .every(
        (r) =>
          r.indicator_consumers[0].id === reads[1].indicator_consumers[0].id,
      ),
  );
  assert.equal(released.length, 1);
  console.log(
    "48 events",
    reads.length - 2,
    "reads",
    Date.now() - start,
    "ms including injection",
  );
  await p.getByRole("link", { name: "更多", exact: true }).click();
  await expect.poll(() => released.length).toBe(2);
  assert.equal(released[1].id, reads[1].indicator_consumers[0].id);
  assert.deepEqual(errors, []);
}).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
