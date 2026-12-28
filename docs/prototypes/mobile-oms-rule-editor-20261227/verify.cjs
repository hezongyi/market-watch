const { chromium } = require(
  require.resolve("@playwright/test", {
    paths: [require("node:path").resolve(__dirname, "../../../web/node_modules")],
  }),
);
const assert = require("node:assert/strict");
async function verify() {
  const browser = await chromium.launch({ args: ["--no-sandbox"] });
  try {
    const page = await browser.newPage({
      viewport: { width: 390, height: 844 },
      isMobile: true,
      hasTouch: true,
    });
    const failures = [];
    page.on("pageerror", (e) => failures.push(e.message));
    page.on("request", (r) => {
      if (r.resourceType() !== "document") failures.push(r.url());
    });
    const base = process.argv[2],
      pause = () => page.waitForTimeout(120),
      tap = (s) => page.tap(s),
      read = (s) => page.locator(s).innerText(),
      btn = (x) => page.getByRole("button", { name: x, exact: true }).tap();
    page.setDefaultTimeout(3000);
    await page.goto(base);
    await pause();
    const first = await read(".quote strong"),
      sl = await read(".stop strong");
    await page.fill('[aria-label="ATR 偏移周期"]', "20");
    await page.fill('[aria-label="ATR 偏移倍数"]', "0.8");
    assert.notEqual(first, await read(".quote strong"));
    assert.equal(sl, await read(".stop strong"));
    await tap(".toggle");
    assert.equal(await read("div.row strong"), await read(".quote strong"));
    await btn("收盘确认");
    assert.match(await read(".quote"), /确认门槛/);
    await btn("添加保护");
    await page.selectOption('[aria-label="保护周期"]', "D1");
    await btn("添加到保护规则");
    assert.match(await read(".guard"), /D1/);
    await tap(".guard");
    await btn("移除保护");
    await btn("趋势线");
    await tap(".linebtn");
    await pause();
    const before = await read(".steps span");
    await btn("下一根");
    assert.notEqual(before, await read(".steps span"));
    const box = await page.locator(".graph").boundingBox();
    await page.mouse.move(box.x + 80, box.y + 120);
    await page.mouse.down();
    await page.mouse.move(box.x + 120, box.y + 130, { steps: 8 });
    await page.mouse.up();
    assert.notEqual(before, await read(".steps span"));
    await tap("#primary");
    await pause();
    assert.ok(await page.locator('.overlay line[stroke-dasharray="5 4"]').count());
    const point = await read(".anchors");
    await btn("D1");
    await btn("H4");
    assert.equal(point, await read(".anchors"));
    await btn("手填价格");
    await page.fill('[aria-label="锚点价格"]', "0");
    assert.ok(await page.isDisabled("#primary"));
    await page.fill('[aria-label="锚点价格"]', "1.06840");
    await tap("#primary");
    await pause();
    const line = await read(".review strong >> nth=0");
    await tap("#primary");
    assert.equal(line, await read(".quote strong"));
    await pause();
    assert.equal(await page.locator(".overlay circle").count(), 2);
    await tap(".linebtn");
    await tap(".anchors button:first-child");
    await btn("上一根");
    await btn("返回");
    await btn("放弃并返回");
    assert.equal(line, await read(".quote strong"));
    for (const [w, h] of [
      [320, 568],
      [375, 812],
      [412, 915],
      [812, 375],
      [1280, 900],
    ]) {
      await page.setViewportSize({ width: w, height: h });
      for (const scene of ["capture", "guard", "editor", "large"]) {
        await page.goto(
          base +
            "?scene=" +
            (scene === "large" ? "editor" : scene) +
            (w === 375 || w === 812 ? "&dark" : ""),
        );
        await pause();
        if (scene === "large") await page.addStyleTag({ content: "body{font-size:21px}" });
        if (scene === "editor" || scene === "large") {
          await tap("#primary");
          await pause();
        }
        const overflow = await page.evaluate(() =>
          Array.from(
            document.querySelectorAll(
              "article,.scroll,.dock,.editor,.shade section,.card,.ohlc,.ohlc button",
            ),
          )
            .filter((e) => e.scrollWidth > e.clientWidth + 1)
            .map((e) => e.className),
        );
        assert.deepEqual(overflow, [], w + " " + scene + " " + overflow.join(","));
        if (process.argv[3])
          await page.screenshot({ path: process.argv[3] + "/" + w + "-" + scene + ".png" });
      }
    }
    assert.deepEqual(failures, []);
    console.log(
      "Passed: ATR isolation, protection, anchor workflow, timeframes, invalid price, cancellation, 20 layouts, no subrequests.",
    );
  } finally {
    await browser.close();
  }
}
verify().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
