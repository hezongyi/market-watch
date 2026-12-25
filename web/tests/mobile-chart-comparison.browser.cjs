const { run } = require("./chart-fixture.cjs");
const fs = require("node:fs");
const assert = require("node:assert/strict");
run(async ({ base, create, seed, requests, errors, hooks }) => {
  const rows = [],
    rounds = Number(process.env.CHART_ROUNDS || 20);
  for (let i = 0; i < rounds; i++)
    for (const study of [false, true])
      for (const engine of i % 2
        ? ["light", "professional"]
        : ["professional", "light"]) {
        const p = await create(),
          light = engine === "light";
        p.setDefaultTimeout(14000);
        await seed(p, engine, study);
        await p.addInitScript(() => {
          window.__responses = [];
          new PerformanceObserver((l) => {
            for (const e of l.getEntries())
              if (/\/api\/charts\/(data|history-loads)$/.test(e.name))
                window.__responses.push([e.startTime, e.responseEnd]);
          }).observe({ type: "resource", buffered: true });
        });
        const btn = (name) =>
          p.getByRole("button", { name, exact: true }).first().click();
        async function measure(
          kind,
          action,
          resolution = "60",
          symbol = "EURUSD",
        ) {
          const n = requests.length,
            started = Date.now(),
            before =
              kind === "cold" || kind === "warm"
                ? 0
                : await p.evaluate(() => performance.now());
          await action();
          await p.waitForFunction(
            ({ light, resolution, symbol }) => {
              if (light)
                return (
                  document.querySelector(".lc-quotes[data-stale=false]") &&
                  document
                    .querySelector(".lc-symbol")
                    ?.textContent.includes(symbol) &&
                  document.querySelector(".lc-strip [aria-pressed=true]")
                    ?.textContent === (resolution === "60" ? "H1" : "D1")
                );
              try {
                const c = window.MW_TEST_WIDGET?.activeChart();
                return (
                  (symbol === "EURUSD" ||
                    c.symbol().toLowerCase().endsWith("c".repeat(64))) &&
                  c?.resolution() === resolution &&
                  c.dataReady() &&
                  document.querySelector(".chart-workspace[aria-busy=false]") &&
                  !document.querySelector(".chart-preview")
                );
              } catch {
                return false;
              }
            },
            { light, resolution, symbol },
          );
          if (study) {
            if (light)
              await p.waitForFunction(() =>
                /SMA \d/.test(
                  document.querySelector(".lc-values")?.textContent || "",
                ),
              );
            else {
              if (
                !(await p.evaluate(
                  () => MW_TEST_WIDGET.activeChart().getAllStudies().length,
                ))
              )
                await p.evaluate(() =>
                  MW_TEST_WIDGET.activeChart()
                    .createStudy("守望 Python SMA", false, false, {
                      period: 20,
                    })
                    .then(() => true),
                );
              await p.waitForFunction(
                () =>
                  MW_TEST_WIDGET.activeChart().getAllStudies().length &&
                  MW_TEST_WIDGET.activeChart().dataReady(),
              );
            }
          }
          const visible = Date.now() - started;
          const result = await p.evaluate(async (before) => {
            await new Promise((r) =>
              requestAnimationFrame(() => requestAnimationFrame(r)),
            );
            const data = window.__responses.filter(([a]) => a >= before);
            return {
              historyMs: data.length ? Math.round(data[0][1] - before) : null,
              settledMs: data.length
                ? Math.round(data.at(-1)[1] - before)
                : null,
              js: performance
                .getEntriesByType("resource")
                .filter((e) => /\.js$/.test(e.name))
                .reduce((n, e) => n + e.transferSize, 0),
              heap: performance.memory?.usedJSHeapSize,
              trace: window.MWMobileChartDiagnostics?.().at(-1),
            };
          }, before);
          rows.push({
            i,
            engine,
            study,
            kind,
            visible,
            interactive: Date.now() - started,
            requests: requests.length - n,
            ...result,
          });
        }
        try {
          await measure("cold", () => p.goto(base + "/m/chart"));
          await measure("warm", () => p.reload());
          await p.goto(base + "/m/more");
          await p.waitForTimeout(1550);
          await measure("preheated", () =>
            p.getByRole("link", { name: "图表", exact: true }).click(),
          );
          await p.getByRole("link", { name: "更多", exact: true }).click();
          await measure("return", () =>
            p.getByRole("link", { name: "图表", exact: true }).click(),
          );
          const visibility = (hidden) =>
            p.evaluate((hidden) => {
              Object.defineProperty(document, "hidden", {
                configurable: true,
                value: hidden,
              });
              Object.defineProperty(document, "visibilityState", {
                configurable: true,
                value: hidden ? "hidden" : "visible",
              });
              document.dispatchEvent(new Event("visibilitychange"));
            }, hidden);
          await visibility(true);
          await p.waitForTimeout(150);
          await measure("resume", () => visibility(false));
          await measure(
            "period",
            () =>
              light
                ? btn("D1")
                : p.evaluate(() =>
                    MW_TEST_WIDGET.activeChart().setResolution("1D"),
                  ),
            "1D",
          );
          if (light) {
            await p.locator(".lc-symbol").click();
            await p.getByText("USDCAD", { exact: true }).first().waitFor();
          }
          await measure(
            "symbol",
            () =>
              light
                ? p.getByText("USDCAD", { exact: true }).first().click()
                : p.evaluate(() =>
                    MW_TEST_WIDGET.activeChart().setSymbol(
                      "MWC:" + "c".repeat(64),
                    ),
                  ),
            "1D",
            "USDCAD",
          );
          console.log(i, engine, study, rows.at(-1).interactive);
          fs.writeFileSync(
            hooks.out + "/comparison.json",
            JSON.stringify(rows, null, 2),
          );
        } catch (e) {
          console.log(
            errors,
            (await p.locator("body").innerText()).slice(0, 250),
          );
          throw e;
        } finally {
          await p.context().close();
        }
      }
  assert.deepEqual(errors, []);
}).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
