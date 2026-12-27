const { run } = require("./chart-fixture.cjs");
const assert = require("node:assert/strict");
const { expect } = require("@playwright/test");
run(async ({ base, create, seed, requests, errors, hooks, priceRules }) => {
  const p = await create();
  p.setDefaultTimeout(5000);
  const click = (name) =>
    p
      .getByRole("button", { name, exact: typeof name === "string" })
      .first()
      .click();
  const back = () =>
    p.evaluate(() =>
      dispatchEvent(new Event("mw-mobile-back", { cancelable: true })),
    );
  const shot = async (name) => {
    await p.waitForTimeout(250);
    assert(
      await p.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    );
    await p.screenshot({ path: hooks.out + "/" + name + ".png" });
  };
  const ready = () =>
    expect(p.locator(".lc-quotes")).toHaveAttribute("data-stale", "false");
  try {
    hooks.catalog.EXTRA = { ...hooks.catalog.SMA, label: "额外通用指标" };
    hooks.catalog.FUTURE = {
      ...hooks.catalog.SMA,
      label: "未来指标",
      render_profile: "unregistered_v2",
    };
    await seed(p);
    await p.goto(base + "/m/chart");
    await ready();
    assert.equal(await p.locator("iframe").count(), 0);
    assert.equal(
      await p.evaluate(() =>
        performance
          .getEntriesByType("resource")
          .some((e) => /charting_library/.test(e.name)),
      ),
      false,
    );
    assert(!requests.some((r) => r.path.startsWith("/api/trading")));
    for (let id = 0; id < 5; id++) {
      await p.evaluate(
        (id) =>
          localStorage.setItem(
            "mw.mobile.candles.v1",
            JSON.stringify({ id, bg: id, reverse: id % 2 === 1 }),
          ),
        id,
      );
      await p.reload();
      await ready();
      await shot("palette-" + id);
    }
    await p.evaluate(() => localStorage.removeItem("mw.mobile.candles.v1"));
    await p.reload();
    await ready();
    for (const width of [320, 375, 412]) {
      for (const dark of [true, false]) {
        if (
          (await p.locator(".mobile-app").getAttribute("data-theme")) !==
          (dark ? "dark" : "light")
        ) {
          await p.getByRole("link", { name: "更多", exact: true }).click();
          await p.getByText("深色模式", { exact: true }).click();
          await p.getByRole("link", { name: "图表", exact: true }).click();
          await ready();
          await expect(p.locator(".mobile-app")).toHaveAttribute(
            "data-theme",
            dark ? "dark" : "light",
          );
        }
        for (const size of [100, 150]) {
          await p.setViewportSize({ width, height: 740 });
          await p.evaluate(
            ({ dark, size }) => {
              document.documentElement.style.fontSize = size + "%";
            },
            { dark, size },
          );
          await shot("chart-" + width + "-" + dark + "-" + size);
        }
      }
    }
    await p.setViewportSize({ width: 740, height: 320 });
    await shot("horizontal");
    await p.setViewportSize({ width: 375, height: 812 });
    await p.evaluate(() => (document.documentElement.style.fontSize = ""));
    await expect
      .poll(() => hooks.subs.some((q) => q.kind === "bars"))
      .toBe(true);
    const sub = hooks.subs.findLast((q) => q.kind === "bars");
    const tail = hooks.bars("H1").at(-1);
    const send = (seq, value, bar = tail) =>
      hooks.streams.at(-1).write(
        "data: " +
          JSON.stringify({
            listener: sub.listener,
            generation: sub.generation,
            sequence: seq,
            as_of: Date.now(),
            result_epoch: 1,
            type: "bars",
            bars: [{ ...bar, high: "110", low: "90", close: value }],
          }) +
          "\n\n",
      );
    send(1, "103.10");
    send(2, "104.20");
    send(1, "102.11");
    await expect(p.locator(".lc-quotes")).toContainText("104.20");
    send(3, "105.10", {
      ...tail,
      start: tail.end,
      end: tail.end + 3600000,
      time_closed: false,
      source_confirmed: false,
    });
    await expect(p.locator(".lc-surface")).toHaveAttribute("data-bars", "501");
    await expect(p.locator(".lc-quotes")).toContainText("形成中");
    const status = (sequence, error) =>
      hooks.streams.at(-1).write(
        "data: " +
          JSON.stringify({
            listener: sub.listener,
            generation: sub.generation,
            sequence,
            result_epoch: 1,
            type: "status",
            error,
          }) +
          "\n\n",
      );
    status(4, "offline");
    await expect(p.locator(".lc-quotes")).toHaveAttribute("data-stale", "true");
    status(5);
    await ready();
    await expect(p.locator(".lc-surface")).toHaveAttribute("data-bars", "500");
    const before = hooks.subs.length;
    hooks.streams.at(-1).end();
    await expect
      .poll(() => hooks.subs.length, { timeout: 15000 })
      .toBeGreaterThan(before);
    await ready();
    await click("H4");
    await ready();
    await click("指标");
    await expect(p.locator('button[aria-label="添加 FUTURE"]')).toContainText(
      "用专业图打开",
    );
    await click("添加 EXTRA");
    await expect(p.locator(".lc-values")).toContainText("EXTRA");
    await click("指标");
    await click("添加 SMA");
    await expect(p.locator(".lc-values")).toContainText("SMA");
    await click("画线");
    await click("趋势线");
    await click("确认 A");
    await p.evaluate(() => {
      const put = IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put = function (value, key) {
        if (String(key).includes("light-chart-drawings-v1")) {
          IDBObjectStore.prototype.put = put;
          throw new DOMException("quota", "QuotaExceededError");
        }
        return put.call(this, value, key);
      };
    });
    await click("确认 B 并保存");
    await expect(p.getByText("本机保存失败，请重试").first()).toBeVisible();
    await expect(p.locator(".lc-editor")).toBeVisible();
    await click("确认 B 并保存");
    await expect(p.locator(".lc-editor")).toHaveCount(0);
    await p.reload();
    await ready();
    await click("画线");
    await expect(p.getByText("用于计划")).toBeVisible();
    await back();
    await p.evaluate(() => {
      const draw = CanvasRenderingContext2D.prototype.fillText;
      window.axisText = [];
      CanvasRenderingContext2D.prototype.fillText = function (text, ...args) {
        if (this.canvas.closest(".lc-surface") && /^\d+\.\d+$/.test(text))
          window.axisText.push(text);
        return draw.call(this, text, ...args);
      };
    });
    await click("十字线");
    for (const height of [760, 680, 812]) {
      await p.evaluate(() => (window.axisText.length = 0));
      await p.setViewportSize({ width: 375, height });
      await shot("cross-" + height);
      const price = Number(
        await p.locator(".lc-surface").getAttribute("data-price"),
      ).toFixed(2);
      assert(
        (await p.evaluate(() => window.axisText)).includes(price),
        "axis must show selected price " + price,
      );
    }
    await click("告警");
    await shot("alert");
    const attempts = [];
    await p.route("**/api/chart-alerts", async (route) => {
      if (route.request().method() !== "POST") return route.continue();
      attempts.push(route.request().postDataJSON());
      if (attempts.length === 1) {
        await route.fetch();
        return route.abort("timedout");
      }
      // Idempotent server returns the original committed row.
      return route.fulfill({ json: priceRules.at(-1) });
    });
    await click("创建告警");
    await click("核查同一次提交");
    assert.equal(attempts.length, 2);
    assert.deepEqual(attempts[0], attempts[1]);
    assert(attempts[0].request_id);
    await expect(p.getByText("核查同一次提交")).toHaveCount(0);

    await expect.poll(() => priceRules.length).toBe(2);
    await p.unroute("**/api/chart-alerts");
    await p.reload();
    await ready();
    await click("图表工具");
    await click("价格告警");
    await shot("rules");
    await click(/EURUSD 告警/);
    await click("保存告警");
    await expect.poll(() => priceRules.at(-1).version).toBe(2);
    assert.equal(priceRules.length, 2);
    await click("图表工具");
    await click(/交易图层/);
    await click(/Fixture/);
    await click("显示持仓、挂单和计划");
    await expect(p.locator(".lc-account")).toContainText("模拟");
    await click(/模拟/);
    await expect(p.getByText(/券商止损/)).toBeVisible();
    await shot("layer");
    await back();
    await click("十字线");
    await click("计划");
    await click("做多");
    await click("复制到新计划草稿");
    await expect(
      p.getByRole("button", { name: "保存草稿", exact: true }),
    ).toBeVisible();
    await shot("draft");
    await p.reload();
    await expect(
      p.getByRole("button", { name: "选择交易账户", exact: false }).first(),
    ).toBeVisible();
    await expect(
      p.getByRole("button", { name: "保存草稿", exact: true }),
    ).toHaveCount(0);
    await p.goto(base + "/m/chart");
    await ready();
    await click("画线");
    await click("用于计划");
    await click(/Fixture/);
    await click("做空");
    await click("复制到新计划草稿");
    await expect(
      p.getByRole("button", { name: "保存草稿", exact: true }),
    ).toBeVisible();
    await shot("line-draft");
    const bar = hooks.bars("H1").at(-4);
    let replay = "short",
      pages = 0;
    const daily = hooks.bars("D1", 120).map((b) => ({
      ...b,
      chart_time: b.start,
      start: b.start - 7200000,
      end: b.end - 7200000,
    }));
    const entry = daily[19].start + 60000,
      exit = daily[115].start + 60000;

    hooks.handle = (path, q, json, url) => {
      if (path.startsWith("/api/chart-alerts/events/fixture-")) {
        const id = path.split("/").at(-1);
        json({
          id,
          occurred_at: bar.start + 60000,
          price: "100.00",
          threshold: "101.00",
          evidence: {
            config: {
              ...priceRules[0].config,
              mode: id.endsWith("intra") ? "intrabar" : "close",
            },
            observation: { bar: id.endsWith("exact") ? bar : undefined },
          },
        });
        return true;
      }
      if (
        path === "/api/charts/data" &&
        q.timeframe === "D1" &&
        replay !== "short"
      ) {
        if (!q.indicators?.length) pages++;
        const rows = daily
          .filter(
            (b) =>
              (!q.before || b.start < q.before) &&
              (replay !== "gap" || b.start !== daily[19].start),
          )
          .slice(-27);
        json({
          ...hooks.source,
          symbol: "EURUSD",
          timeframe: "D1",
          basis: "bid",
          bars: rows,
          indicators: (q.indicators || []).map((spec) => ({
            ...spec,
            series: [
              {
                key: "value",
                values: rows.map((b) => ({ time: b.start, value: +b.close })),
              },
            ],
          })),
          has_more: rows[0]?.start > daily[0].start,
          as_of: Date.now(),
        });
        return true;
      }
      if (path === "/api/trading/archive/detail") {
        assert.equal(url.searchParams.get("replay_zone"), "UTC");
        json({
          account_id: "fixture-demo",
          id: "order",
          open_price: "100.00",
          close_price: "101.00",
          symbol: "EURUSD",
          lots: "0.01",
          side: "buy",
          chart: {
            symbol: "MWC:" + hooks.source.composite_id,
            revision_id: hooks.source.revision_id,
            open_ms: replay !== "short" ? entry : hooks.bars("M1").at(-8).start,
            close_ms: replay !== "short" ? exit : hooks.bars("M1").at(-3).start,
          },
        });
        return true;
      }
    };
    for (const mode of ["exact", "intra", "approx"]) {
      await p.goto(base + "/m/chart?event=fixture-" + mode);
      await expect(p.getByRole("button", { name: "定位触发" })).toHaveAttribute(
        "aria-pressed",
        "true",
      );
      await shot("event-" + mode);
    }
    await p.evaluate(() =>
      history.replaceState(
        {
          ...history.state,
          usr: {
            replay: { account_id: "fixture-demo", id: "order", zone: "UTC" },
          },
        },
        "",
        "/m/chart?event=trade-order",
      ),
    );
    await p.reload();
    await expect(
      p.getByRole("button", { name: "重新定位成交" }),
    ).toHaveAttribute("aria-pressed", "true");
    await shot("trade");
    replay = "month";
    await p.reload();
    await expect(
      p.getByRole("button", { name: "重新定位成交" }),
    ).toHaveAttribute("aria-pressed", "true");
    assert(pages >= 4);
    await expect(p.locator(".lc-values")).toContainText(/SMA \d/);
    await shot("trade-month");
    replay = "gap";
    await p.reload();
    await expect(p.getByText(/该时段没有可核对的 K 线/).first()).toBeVisible();
    await expect(
      p.getByRole("button", { name: "重新定位成交" }),
    ).not.toHaveAttribute("aria-pressed", "true");

    await p.goto(base + "/m/chart?event=trade-missing");
    await expect(p.getByText("复盘引用已失效，请从历史重新打开")).toBeVisible();
    assert(
      !requests.some((r) => r.path.includes("/chart-alerts/events/trade-")),
    );
    assert(
      !requests.some(
        (r) => r.path.startsWith("/api/trading") && r.method !== "GET",
      ),
    );
    assert.deepEqual(errors, []);
    console.log("light chart browser passed");
  } catch (e) {
    console.error(errors, (await p.locator("body").innerText()).slice(0, 550));
    await shot("failed");
    throw e;
  }
}).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
