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
    assert.deepEqual(errors, []);
  }
  console.log("20 engine changes passed");
}).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
