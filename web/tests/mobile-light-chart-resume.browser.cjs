const { run } = require("./chart-fixture.cjs");
const { expect } = require("@playwright/test");
const assert = require("node:assert/strict");
run(async ({ hooks, base, create, seed, errors }) => {
  const p = await create();
  await seed(p);
  const quote = p.locator(".lc-quotes");
  const ready = () => expect(quote).toHaveAttribute("data-stale", "false");
  const link = (name) => p.getByRole("link", { name, exact: true }).click();
  const visibility = (hidden) =>
    p.evaluate((hidden) => {
      Object.defineProperty(document, "hidden", {
        value: hidden,
        configurable: true,
      });
      Object.defineProperty(document, "visibilityState", {
        value: hidden ? "hidden" : "visible",
        configurable: true,
      });
      document.dispatchEvent(new Event("visibilitychange"));
    }, hidden);
  await p.goto(base + "/m/chart");
  await ready();
  const samples = [];
  let spans;
  hooks.handle = async (path, q) => {
    if (
      !spans ||
      q.timeframe !== "H1" ||
      !["/api/market-data/resolve", "/api/charts/data"].includes(path)
    )
      return false;
    const span = (spans[path.split("/").at(-1)] = { start: Date.now() });
    await new Promise((r) => setTimeout(r, 180));
    span.end = Date.now();
    return false;
  };
  for (let i = 0; i < 20; i++) {
    const foreground = i % 2 === 0;
    if (foreground) await visibility(true);
    else await link("更多");
    await expect(quote).toHaveAttribute("data-stale", "true");
    const start = Date.now();
    spans = {};
    if (foreground) await visibility(false);
    else await link("图表");
    await ready();
    const { resolve, data } = spans;
    assert(resolve.end && data.end);
    assert(
      Math.max(resolve.start, data.start) < Math.min(resolve.end, data.end),
      "history must overlap metadata on resume",
    );
    samples.push({
      mode: foreground ? "resume" : "return",
      elapsed: Date.now() - start,
      overlap:
        Math.min(resolve.end, data.end) - Math.max(resolve.start, data.start),
    });
    spans = null;
  }
  assert.deepEqual(errors, []);
  console.log(JSON.stringify(samples));
}).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
