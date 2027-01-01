const { chromium } = require("@playwright/test"),
  assert = require("node:assert/strict");
(async () => {
  const b = await chromium.launch({ executablePath: process.env.CHROME, args: ["--no-sandbox"] });
  try {
    const page = await b.newPage(),
      errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("request", (r) => {
      if (!r.url().startsWith("file:")) errors.push(r.url());
    });
    await page.goto("file://" + process.argv[2]);
    for (const width of [390, 320, 375, 412, 1200]) {
      await page.setViewportSize({ width, height: 844 });
      for (const big of [false, true])
        for (const light of [false, true]) {
          const result = await page.evaluate(
            ({ big, light }) => {
              document.body.classList.toggle("light", light);
              document.documentElement.classList.toggle("large", big);
              let failures = [];
              scenes.forEach((s, i) => {
                render(i);
                for (const sel of [".action", ".chart", ".summary"]) {
                  document.querySelector(sel).click();
                  if (!dialog.open || dialog.scrollWidth > dialog.clientWidth + 1) failures.push(s.id + sel);
                  dialog.close();
                }
                if (
                  document.body.scrollWidth > innerWidth ||
                  [...document.querySelectorAll(".card,.card button,.metrics span,.row")].some(
                    (x) => x.scrollWidth > x.clientWidth + 1,
                  )
                )
                  failures.push(s.id);
                if (s.q && document.querySelectorAll("#plot .entry-plot g:not([data-level]) > rect").length !== 36)
                  failures.push(s.id + " plot");
                if (s.trend && document.querySelectorAll("#plot circle").length !== 2) failures.push("anchors");
                if (!!document.querySelector(".action .track") !== !!s.r) failures.push("progress");
                if (document.querySelectorAll(".card .metrics strong").length !== 3) failures.push("metrics");
                if (!s.q && document.querySelector("#plot svg")) failures.push("missing quote");
                for (const t of document.querySelectorAll("#plot [data-level] text"))
                  if (t.getBBox().x < 0 || t.getBBox().y < 0) failures.push(s.id + " clipped");
              });
              render(0);
              return [scenes.length, failures];
            },
            { big, light },
          );
          if (result[1].length) console.log(width, big, light, result[1].slice(0, 5));
          assert.equal(result[0], 27);
          errors.push(...result[1]);
          if (!big && !light && [390, 1200].includes(width))
            await page.screenshot({ path: "/out/next" + width + ".png" });
        }
    }
    await page.setViewportSize({ width: 375, height: 812 });
    await page.evaluate(() => {
      document.body.classList.remove("light");
      document.documentElement.classList.remove("large");
    });
    await page.screenshot({ path: "/out/next375.png" });
    for (const id of ["trend", "different", "part", "add", "sent"]) {
      await page.selectOption("select", id);
      await page.screenshot({ path: "/out/next-" + id + ".png" });
    }
    assert.deepEqual(errors.slice(0, 10), []);
    console.log("27 scenes × 5 viewport widths × 2 sizes × 2 themes passed");
  } finally {
    await b.close();
  }
})();
