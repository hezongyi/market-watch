const { run } = require("./chart-fixture.cjs");
const { expect } = require("@playwright/test");
const assert = require("node:assert/strict");
run(async ({ create, base, seed, errors }) => {
  const p = await create();
  p.setDefaultTimeout(15000);
  const link = (name) => p.getByRole("link", { name, exact: true }).click();
  const btn = (name) =>
    p
      .getByRole("button", { name, exact: typeof name === "string" })
      .first()
      .click();
  await seed(p, "professional");
  await p.goto(base + "/m/chart");
  p.on("pageerror", (e) => console.error(e.stack));
  const native = () =>
    expect(p.locator(".chart-workspace")).toHaveAttribute(
      "aria-busy",
      "false",
      { timeout: 30000 },
    );
  await native();
  const cdp = await p.context().newCDPSession(p);
  await cdp.send("Performance.enable");
  const samples = [];
  for (let i = 0; i < 20; i++) {
    await link("更多");
    await btn(/图表类型/);
    await btn(i % 2 ? "专业图表" : "轻量图表");
    await link("图表");
    if (i % 2) await native();
    else
      await expect(p.locator(".lc-quotes")).toHaveAttribute(
        "data-stale",
        "false",
      );
    assert.equal(
      await p.locator(".lc-surface,.mobile-chart-canvas iframe").count(),
      1,
    );
    if (i % 2 === 0) {
      const owners = await p.evaluate(() => {
        // The fixture exposes native handles for assertions. Drop only these
        // test handles before measuring retained production objects.
        delete window.MW_TEST_WIDGET;
        delete window.MW_TEST_OPTIONS;
        return Object.keys(window).filter((k) => /^tradingview_/.test(k));
      });
      assert.deepEqual(owners, []);
    }
    await p.waitForTimeout(350);
    await cdp.send("HeapProfiler.collectGarbage");
    const counts = await cdp.send("Memory.getDOMCounters");
    const heap = await cdp.send("Runtime.getHeapUsage");
    samples.push({
      engine: i % 2 ? "professional" : "light",
      listeners: counts.jsEventListeners,
      documents: counts.documents,
      heap: heap.usedSize,
    });
    assert.deepEqual(errors, []);
  }
  console.log(JSON.stringify(samples));
  for (const engine of ["light", "professional"]) {
    const group = samples.filter((s) => s.engine === engine);
    const first = group[2],
      last = group.at(-1);
    assert(group.every((s) => s.documents === (engine === "light" ? 1 : 2)));
    assert(last.listeners <= first.listeners + 10);
    assert(last.heap <= first.heap * 1.2);
  }
  console.log("20 engine changes passed");
}).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
