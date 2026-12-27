const { chromium } = require(
  require.resolve("@playwright/test", {
    paths: [__dirname, require("node:path").resolve(__dirname, "../../../web")],
  }),
);
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch({ args: ["--no-sandbox"] });
  try {
    const page = await browser.newPage({
      viewport: { width: 390, height: 844 },
      hasTouch: true,
      isMobile: true,
    });
    const errors = [];
    page.setDefaultTimeout(2000);
    page.on("pageerror", console.error);
    page.on("pageerror", (err) => errors.push(String(err)));
    page.on("request", (req) => {
      if (req.resourceType() !== "document") errors.push(req.url());
    });
    await page.goto(process.argv[2] || "file:///tmp/index.html");
    const wait = () => page.waitForTimeout(80);
    const tap = async (s) => {
      await page.tap(s);
      await wait();
    };
    const cdp = await page.context().newCDPSession(page);
    const send = (type, points) =>
      cdp.send("Input.dispatchTouchEvent", {
        type: "touch" + type,
        touchPoints: points.map(([x, y], id) => ({ x, y, id })),
      });
    const drag = async (x, y, dx, dy, ms = 0) => {
      await send("Start", [[x, y]]);
      if (ms) await page.waitForTimeout(ms);
      for (let j = 1; j <= 4; j++) await send("Move", [[x + (j * dx) / 4, y + (j * dy) / 4]]);
      await send("End", []);
      await wait();
    };
    const stats = () =>
      page.evaluate(() => ({
        frame,
        cursor,
        manual,
        levels: prices(),
        height: h(),
        span: ps.getVisibleRange().to - ps.getVisibleRange().from,
        range: ts.getVisibleLogicalRange(),
        show: !$("cursor").hidden,
        labels: Array.from($("marks").children)
          .filter((el) => !el.classList.contains("off"))
          .map((el) => el.offsetTop),
      }));
    await page.waitForFunction(() => document.querySelector(".level span")?.textContent);
    const start = await stats();
    console.log("initial", start);
    assert.equal(start.frame, "H4");
    await page.touchscreen.tap(148, 380);
    await wait();
    const first = await stats();
    assert(first.show);
    assert.equal(first.height, start.height);
    for (let j = 0; j < 10; j++) {
      const old = await stats();
      await drag(85, 430, 19 * (j % 2 ? 1 : -1), 16 * (j % 2 ? 1 : -1));
      const next = await stats();
      assert.notEqual(old.cursor.i, next.cursor.i);
      assert.notEqual(old.cursor.price, next.cursor.price);
      assert.equal(old.range.from, next.range.from);
    }
    const before = await stats();
    await drag(352, 420, 0, -92);
    const scaled = await stats();
    assert(scaled.manual && scaled.span < before.span);
    assert.deepEqual(scaled.cursor, before.cursor);
    await page.touchscreen.tap(350, 426);
    await page.touchscreen.tap(350, 426);
    await wait();
    assert(!(await stats()).manual);
    await send("Start", [
      [100, 390],
      [210, 390],
    ]);
    await send("Move", [
      [60, 390],
      [250, 390],
    ]);
    await send("End", []);
    await wait();
    assert.deepEqual((await stats()).cursor, before.cursor);
    assert((await stats()).range.from > before.range.from);
    await tap('[data-key="high"]');
    await tap("#left");
    assert.equal((await stats()).cursor.key, "high");
    const high = (await stats()).cursor.price;
    await tap("#inc");
    assert.equal((await stats()).cursor.price, high + 1);
    for (const f of ["D1", "W1", "H4", "H1", "M15", "H4"]) {
      await tap('[data-frame="' + f + '"]');
      const curr = await stats();
      assert.equal(curr.frame, f);
      assert.equal(curr.cursor.price, high + 1);
      assert.deepEqual(curr.levels, start.levels);
    }
    await tap("#latest");
    await drag(145, 400, 55, 12);
    assert(!(await stats()).cursor);
    await drag(155, 400, 34, 15, 420);
    assert((await stats()).show);
    await tap("#latest");
    assert(!(await stats()).cursor);
    await tap("#fit");
    assert.equal((await stats()).labels.length, 3);
    await tap('[data-level="1"]');
    assert.equal((await stats()).frame, "D1");
    assert.equal((await stats()).cursor.key, "high");
    assert.equal(await page.locator("#actions button:disabled").count(), 1);
    await tap("#settings");
    await tap('[data-action="stop"]');
    const price = (await stats()).cursor.price;
    await tap('[data-field="1"]');
    assert.equal((await stats()).levels[1], price);
    await tap("#settings");
    await tap('[data-action="reset"]');
    for (const width of [320, 375, 412]) {
      await page.setViewportSize({ width, height: width === 320 ? 640 : 844 });
      for (const dark of [true, false])
        for (const size of [16, 24]) {
          await page.evaluate(
            ([d, s]) => {
              dark = d;
              theme();
              document.documentElement.style.fontSize = s + "px";
            },
            [dark, size],
          );
          for (let i = 0; i < 2; i++) {
            await tap("#inspect");
            const overflow = await page.evaluate(() =>
              [...document.querySelectorAll("main,nav,footer,#ohlc,#prices,#actions,.fine,#times")]
                .filter((el) => el.scrollWidth > el.clientWidth + 1)
                .map((el) => el.id || el.tagName),
            );
            if (overflow.length) await page.screenshot({ path: "/tmp/entry-chart-overflow.png" });
            assert.deepEqual(overflow, [], width + " / " + size + " / " + overflow);
          }
        }
    }
    assert.deepEqual(errors, []);
    console.log(
      "PASS gestures, scale, periods, stop reference, mock writeback, viewport and theme checks",
    );
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
