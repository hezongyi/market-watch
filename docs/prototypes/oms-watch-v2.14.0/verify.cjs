const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME });
  try {
    const page = await browser.newPage({
      viewport: { width: 1366, height: 950 },
      isMobile: true,
      hasTouch: true,
    });
    page.setDefaultTimeout(2800);
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("request", (r) => {
      if (r.resourceType() !== "document" && /^https?:/.test(r.url())) errors.push(r.url());
    });
    const base = process.argv[2] || "file:///out/index.html";
    const ui = (s) => page.locator("article " + s);
    const shot = async (name) => page.screenshot({ path: "/out/" + name + ".png" });
    const scene = async (s) => {
      await page.locator(".bar select").selectOption(s);
      await page.locator('[data-screen="' + s + '"]').waitFor();
    };
    const click = (t) => page.locator("article").getByText(t, { exact: true }).first().click();
    const label = (t) => page.locator("article").getByLabel(t, { exact: true });
    const text = async (t) => assert.ok((await page.locator("article").innerText()).includes(t), t);
    const check = async (name) => {
      const overflow = await page.evaluate(() =>
        [...document.querySelectorAll("body,main,article,article *")]
          .filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth + 1 && el.tagName !== "INPUT")
          .map((el) => [el.tagName, el.className, el.scrollWidth, el.clientWidth]),
      );
      assert.deepEqual(overflow, [], name + " " + JSON.stringify(overflow));
    };
    await page.goto(base);
    await ui(".plan").first().waitFor();
    assert.equal(await ui(".plan").count(), 5);
    await shot("desktop");
    await page.locator("nav button").nth(1).click();
    await shot("desktop-form");
    const expected = {
      checking: "缺少最近一根 H1",
      list: "正在值守",
      edit: "初始止损",
      review: "15.48 USD",
      waiting: "已确认 3 票",
      partial: "仍挂 0.04 手",
      held: "均已核实止损",
      safe: "已移至各自开仓价",
      offline: "当前保护未知",
      unknown: "保本修改回执缺失",
      closed: "无未决指令",
    };
    let count = 0;
    for (const width of [390, 320, 375, 412])
      for (const light of [false, true])
        for (const big of [false, true]) {
          await page.setViewportSize({ width, height: width === 320 ? 568 : 844 });
          await page.goto(base + "?" + (big ? "big&" : "") + (light ? "light" : "dark"));
          await page.locator("[data-screen=list]").waitFor();
          for (const [s, t] of Object.entries(expected)) {
            await scene(s);
            await text(t);
            await check(s + " " + width + " " + big);
            count++;
            if (width === 390 && !big) await shot(s + (light ? "-light" : ""));
            if (s === "edit") {
              await ui(".link").first().click();
              await check("chart");
              if (width === 390 && !big && !light) await shot("chart");
              await click("使用这条趋势线");
            }
            if (s === "unknown") {
              await ui(".link").first().click();
              await check("tickets");
              await text("DEMO-07");
              if (width === 390 && !big && !light) await shot("tickets");
              await label("返回").click();
            }
          }
        }
    await page.goto(base);
    await label("新建计划").click();
    await label("总手数").fill("0.02");
    await text("减至 2 票");
    await label("总手数").fill("0.05");
    await text("0.01 + 0.02 + 0.02");
    await label("初始止损").fill("1.05");
    assert.ok(await ui(".primary").isDisabled());
    await label("初始止损").fill("1.06500");
    await click("固定止盈");
    await ui(".link").first().click();
    await click("H4");
    await label("锚点1").selectOption("13");
    await click("使用这条趋势线");
    await click("审阅计划");
    await text("1.05000");
    await label("返回").click();
    await click("审阅计划");
    await click("模拟批准并启动");
    await text("H4 换柱");
    await click("演示成交");
    await click("演示保本");
    await click("演示平仓");
    await text("无未决指令");
    await click("回到列表");
    await text("已结束");
    await scene("edit");
    await click("做多");
    await text("Buy Stop");
    await click("到价移至保本");
    await click("审阅计划");
    await text("未启用");
    await click("模拟批准并启动");
    await click("演示成交");
    await text("固定止损");
    await click("演示平仓");
    await scene("checking");
    await click("演示行情恢复");
    await text("券商已确认 3 票");
    await scene("partial");
    await click("演示余单成交");
    await text("持仓 0.06 手");
    await scene("offline");
    await click("演示重连成功");
    await text("等待保本");
    await scene("unknown");
    await click("回到列表");
    await text("需要处理");
    assert.deepEqual(errors, []);
    console.log("Passed", count, "scene checks plus flow, ticket, chart and desktop checks");
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
