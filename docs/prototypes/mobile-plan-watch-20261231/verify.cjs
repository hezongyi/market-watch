const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME });
  try {
    const page = await browser.newPage({ viewport: { width: 1440, height: 960 }, hasTouch: true, isMobile: true });
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("request", (r) => {
      if (r.resourceType() !== "document" && r.url().startsWith("http")) errors.push(r.url().split("?")[0]);
    });
    const $ = (s) => page.locator(s);
    const shot = (name) => page.screenshot({ path: "/out/" + name + ".png" });
    page.setDefaultTimeout(3500);
    await page.goto(process.argv[2] || "file:///out/index.html");
    await $(".plan").first().waitFor();
    await shot("pc");
    await $(".plan").nth(3).click();
    await shot("pc2");
    await $(".detail button").first().click();
    await page.setViewportSize({ width: 390, height: 844 });
    await shot("list");
    for (let i = 0; i < 5; i++) {
      await $(".plan").nth(i).click();
      await shot("plan" + i);
      await $(".actions button").first().click();
      assert.equal(await $(".rule").count(), [1, 3, 3, 3, 1][i]);
      if (i === 3) await shot("tickets");
      await $(".detail button").first().click();
      await $(".detail button").first().click();
    }
    const check = async (key) => {
      const bad = await page.evaluate(() =>
        [...document.querySelectorAll("body,main,.toolbar,.frame.app,.app *")]
          .filter((el) => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
          .map((el) => [el.tagName, el.className, el.clientWidth, el.scrollWidth]),
      );
      assert.deepEqual(bad, [], key + " " + JSON.stringify(bad));
    };
    const back = () => $(".detail button").first().click();
    await $(".filters button").last().click();
    assert.equal(await $(".plan").count(), 1);
    await $(".plan").click();
    await $(".switch button").last().click();
    await $(".swap").click();
    assert(await $(".before img").evaluate((i) => i.complete && i.naturalWidth === 390));
    await $(".switch button").first().click();
    await $(".graph").click();
    await check("chart");
    await back();
    await $(".rule button").first().click();
    assert((await $(".proof").innerText()).includes("部分成交"));
    await $(".more button").first().click();
    assert((await $(".log").innerText()).includes("17:23"));
    await back();
    await back();
    await $(".filters button").first().click();
    for (const width of [320, 375, 412]) {
      await page.setViewportSize({ width, height: width === 320 ? 640 : 820 });
      for (const light of [false, true]) {
        for (const big of [false, true]) {
          await page.goto(
            (process.argv[2] || "file:///out/index.html") +
              "?size=" +
              width +
              (light ? "&light" : "") +
              (big ? "&big" : ""),
          );
          await $(".plan").first().waitFor();
          const scene = [width, light, big].join("-");
          await check(scene);
          if (width === 375 || (width === 320 && big)) await shot(scene);
          for (const i of [0, 1, 2, 3, 4]) {
            await $(".plan").nth(i).click();
            await check(scene + "-" + i);
            if (i === 3 && width === 375) await shot(scene + "cad");
            await $(".actions button").first().click();
            await check(scene + "-ticket-" + i);
            await back();
            await back();
          }
        }
      }
    }
    console.log("12 combinations, 5 details and 5 ticket pages each");
    await page.setViewportSize({ width: 375, height: 812 });
    await $(".toolbar > button").first().click();
    await $("dialog .scenes button").nth(4).click();
    assert(await $(".app .graph").isVisible());
    await back();
    await $("nav button").nth(2).click();
    assert.equal(await $(".app .row").count(), 5);
    await $(".app .row").last().click();
    assert(await $(".app .hero").isVisible());
    await back();
    await back();
    await $('.toolbar [aria-label="深色"]').click();
    await $('.toolbar [aria-label="大字号"]').click();
    assert.equal(await $(".app").evaluate((el) => getComputedStyle(el).fontSize), "14px");
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})();
