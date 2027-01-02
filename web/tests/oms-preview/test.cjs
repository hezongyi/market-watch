const { chromium } = require("playwright");
const { createServer } = require("node:http");
const { readFileSync } = require("node:fs");
const assert = require("node:assert/strict");
const dir = __dirname + "/../../../artifacts/v215/preview";
const calls = [];
const server = createServer((req, res) => {
  const name = req.url === "/" ? "index.html" : req.url.slice(1);
  if (!/^(index\.html|assets\/[\w.-]+\.(css|js))$/.test(name)) {
    calls.push(name);
    res.writeHead(404).end();
    return;
  }
  res.setHeader(
    "Content-Type",
    name.endsWith("js")
      ? "text/javascript"
      : name.endsWith("css")
        ? "text/css"
        : "text/html",
  );
  res.end(readFileSync(dir + "/" + name));
});
(async () => {
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const browser = await chromium.launch({ executablePath: process.env.CHROME });
  try {
    for (const width of [390, 320, 412]) {
      const page = await browser.newPage({ viewport: { width, height: 844 } });
      page.setDefaultTimeout(3500);
      page.on("pageerror", (e) => {
        console.error(e);
        calls.push(e.message);
      });
      page.on("console", (e) => {
        if (e.type() === "error") console.log(e.text());
      });
      page.on("request", (r) => {
        if (["fetch", "xhr", "websocket"].includes(r.resourceType()))
          calls.push(r.url());
      });
      await page.goto(
        width === 390
          ? "file://" + dir + "/../OMS-R4.html"
          : "http://127.0.0.1:" + server.address().port,
      );
      const shot = async (name) => {
        await page.waitForTimeout(200);
        assert(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
        );
        await page.screenshot({
          path: dir + "/../out/" + name + width + ".png",
        });
      };
      const click = (name) =>
        page.getByRole("button", { name, exact: true }).click();
      if (width === 412) await click("切换主题");
      await shot("home");
      await click("新建复盘");
      await page.locator('.trade-canvas[data-ready="true"]').waitFor();
      await click("绘制示例趋势线");
      await shot("chart");
      await click("创建计划");
      await shot("review");
      await click("模拟启动");
      await shot("pending");
      await click("下一事件");
      await shot("position");
      await page.locator(".trading-plan-row").click();
      await click("调整保护");
      await click("模拟确认");
      await click("订单");
      await shot("orders");
      await page.locator(".trading-order-row").first().click();
      await shot("ticket");
      await click("返回");
      await click("返回");
      await page.reload();
      await page.getByText("继续复盘", { exact: false }).click();
      await click("下一事件");
      await click("图表");
      await shot("protected");
      await click("下一事件");
      await click("结果");
      await shot("result");
      await page.getByText("三笔止盈 · 2.00 R").waitFor();
      await page.close();
      console.log(width, "OK");
    }
    assert.deepEqual(calls, []);
  } finally {
    await browser.close();
  }
})()
  .catch((e) => {
    console.error(e);
    process.exitCode = 1;
  })
  .finally(() => server.close());
