const assert = require("node:assert/strict"),
  fs = require("node:fs"),
  path = require("node:path");
const { expect } = require("@playwright/test");
module.exports = async ({
  page,
  context,
  out,
  shot,
  close,
  refresh,
  choose,
  errors,
  instrument,
  datasetId,
  revision,
  setRows,
  emitQuotes,
  quoteWrites,
  quoteSubscriptions,
  displayWrites,
  setDisplayFailure,
}) => {
  const at = Date.parse("2026-12-01T00:00:00Z");
  const row = (code, id, precision, threshold) => ({
    id: "rule-" + code,
    version: 1,
    control_revision: 1,
    run: 1,
    name: code + " 突破观察",
    status: "active",
    health: "ready",
    count: 0,
    max_triggers: 3,
    effective_at: Date.now() - 10000,
    created_at: Date.now(),
    updated_at: Date.now(),
    condition_summary: code + " 上穿 " + threshold,
    display_identity: { code, source: "composite" },
    market_identity: {
      precision,
      dataset_id: datasetId,
      target_identity: { source: "oanda", provider_symbol: code, basis: "bid" },
    },
    execution: {
      state: "monitoring",
      last_checked_at: Date.now(),
      last_evaluated_at: Date.now(),
      taken_over_at: Date.now(),
    },
    config: {
      name: code + " 突破观察",
      instrument: id,
      series_kind: "composite",
      source: "composite",
      timeframe: "M5",
      mode: "close",
      condition: {
        relation: "cross_up",
        left: { kind: "price" },
        right: { kind: "constant", value: threshold },
      },
      max_triggers: 3,
      expires_at: at,
      message: "",
      notify_web: true,
      notify_ntfy: false,
      late_delivery: "log_only",
      association: null,
      calculation_version: "chart-python-v1",
      composite_revision_id: revision,
    },
  });
  const eur = row("EURUSD", instrument, 5, "1.09600"),
    jpy = row("USDJPY", "b".repeat(64), 3, "154.300"),
    gold = row("XAUUSD", "c".repeat(64), 3, "3559.000"),
    stock = row("AAPL", "d".repeat(64), 2, "192.00");
  const duplicate = { ...structuredClone(eur), id: "rule-EURUSD-second" };
  const range = {
    ...structuredClone(gold),
    id: "rule-range",
    config: {
      ...gold.config,
      condition: {
        relation: "exit",
        left: { kind: "price" },
        lower: "3500.000",
        upper: "3600.000",
      },
    },
  };
  setRows([eur, duplicate, jpy, gold, stock, range]);
  await refresh();
  const first = page.locator(".alert-rule").first();
  await expect(page.locator(".alert-rule")).toHaveCount(6);
  await expect(first).toContainText("低于目标 0.00056");
  await expect(first.locator(".alert-threshold sup")).toHaveText("0");
  await expect(first.locator(".alert-rule-quote sup")).toHaveText("4");
  await expect(first.locator(".alert-rule-expiry")).toContainText(
    "12-01 08:00 UTC+8",
  );
  assert.equal(
    [...quoteSubscriptions.values()].filter(
      (q) => q.query.instrument === instrument,
    ).length,
    1,
    "duplicate rules share one quote listener",
  );
  const dynamic = {
    ...structuredClone(jpy),
    config: {
      ...jpy.config,
      condition: {
        ...jpy.config.condition,
        left: {
          kind: "indicator",
          indicator: { name: "RSI", params: { period: 14 } },
        },
      },
    },
  };
  setRows([eur, duplicate, dynamic, gold, stock, range]);
  await refresh();
  await expect
    .poll(
      () =>
        [...quoteSubscriptions.values()].filter(
          (q) => q.query.instrument === jpy.config.instrument,
        ).length,
    )
    .toBe(0);
  setRows([eur, duplicate, jpy, gold, stock, range]);
  await refresh();
  await expect
    .poll(
      () =>
        [...quoteSubscriptions.values()].filter(
          (q) => q.query.instrument === jpy.config.instrument,
        ).length,
    )
    .toBe(1);
  emitQuotes("MWC:" + instrument, { price: "1.09580" });
  await expect(first).toContainText("低于目标 0.00020");
  emitQuotes("MWC:" + instrument, {
    price: "1.09580",
    at: Date.now() - 120000,
  });
  // An older sample cannot replace newer quote; a new stale status must still
  // suppress the distance even when its underlying quote clock is unchanged.
  emitQuotes("MWC:" + instrument, { price: "1.09580", fetch_status: "stale" });
  await expect(first).toContainText("末次报价");
  await expect(first).not.toContainText("低于目标");
  emitQuotes("MWC:" + instrument, {
    price: "1.09000",
    at: Date.now() - 120000,
    price_type: "confirmed_m1_close",
    quote_ready: false,
  });
  await expect(first).toContainText("末次报价");
  await expect(first).not.toContainText("低于目标");
  await expect(
    first.locator(".alert-rule-quote .alert-price-number"),
  ).toHaveAttribute("aria-label", "1.09580");
  emitQuotes("MWC:" + instrument, {
    price: "1.09570",
    price_type: "sampled_candle_close",
    quote_ready: false,
    candle_ready: true,
  });
  await expect(first).toContainText("低于目标 0.00030");
  emitQuotes("MWC:" + instrument, {
    price: "1.09580",
    identity: { source: "fxcm", provider_symbol: "EURUSD", basis: "bid" },
  });
  await expect(first).toContainText("来源待核实");
  emitQuotes("MWC:" + instrument, { price: "1.09544" });
  await expect(first).toContainText("低于目标 0.00056");
  for (const width of [375, 412])
    for (const theme of ["dark", "light"])
      for (const font of [14, 21]) {
        await page.setViewportSize({ width, height: 880 });
        await page.evaluate(
          (size) => (document.documentElement.style.fontSize = size + "px"),
          font,
        );
        if (
          (await page.locator(".mobile-app").getAttribute("data-theme")) !==
          theme
        ) {
          await page.getByRole("link", { name: "更多", exact: true }).click();
          await page.getByRole("button", { name: /显示主题/ }).click();
          await page
            .getByRole("link", { name: /告警/, exact: false })
            .last()
            .click();
        }
        await shot(`prices-${width}-${theme}-${font}`);
        const overlap = await page.locator(".alert-rule").evaluateAll((nodes) =>
          nodes.some((node) => {
            const a = node
                .querySelector(".alert-rule-open")
                .getBoundingClientRect(),
              b = node.querySelector("[role=switch]").getBoundingClientRect();
            return (
              Math.min(a.right, b.right) > Math.max(a.left, b.left) &&
              Math.min(a.bottom, b.bottom) > Math.max(a.top, b.top)
            );
          }),
        );
        assert.equal(overlap, false, "rule body and switch do not overlap");
      }
  await page.evaluate(() => (document.documentElement.style.fontSize = "14px"));
  await page.getByRole("link", { name: "更多", exact: true }).click();
  await page.getByRole("button", { name: /显示时区/ }).click();
  const tz = page.getByRole("dialog", { name: "显示时区", exact: true });
  await expect(tz).toContainText("北京时间");
  await shot("timezone-default");
  await tz.getByLabel("显示时区", { exact: true }).fill("UTC");
  await tz.getByRole("radio", { name: /协调世界时/ }).check();
  setDisplayFailure(true);
  await tz.getByRole("button", { name: "应用时区", exact: true }).click();
  await expect(tz).toContainText("设置保存失败");
  await expect(
    page.locator(".mobile-setting-row").filter({ hasText: "显示时区" }),
  ).toContainText("UTC+8");
  setDisplayFailure(false);
  await tz.getByRole("button", { name: "应用时区", exact: true }).click();
  await expect(
    tz.getByRole("button", { name: "应用时区", exact: true }),
  ).toBeDisabled();
  await close(tz);
  await page.getByRole("link", { name: /告警/, exact: false }).last().click();
  await expect(first.locator(".alert-rule-expiry")).toContainText(
    "12-01 00:00 UTC+0",
  );
  assert.equal(eur.config.expires_at, at);
  await first.locator(".alert-rule-open").click();
  const detail = page.getByRole("dialog", { name: "规则详情", exact: true });
  await detail.getByRole("button", { name: "编辑条件", exact: true }).click();
  const editor = page.getByRole("dialog", { name: "编辑告警", exact: true });
  await editor.getByRole("button", { name: "更多设置", exact: true }).click();
  await expect(editor.locator("#alert-expiry")).toHaveValue("2026-12-01T00:00");
  await shot("expiry-utc");
  await close(editor);
  await page.reload();
  await expect(
    page.locator(".alert-rule").first().locator(".alert-rule-expiry"),
  ).toContainText("UTC+0");
  // Delayed save spans offline/online effects; its own finally must still release saving.
  await page.getByRole("link", { name: "更多", exact: true }).click();
  await page.getByRole("button", { name: /显示时区/ }).click();
  await tz.getByLabel("显示时区", { exact: true }).fill("New York");
  await tz.getByRole("radio", { name: /America\/New York/ }).check();
  let releaseSave;
  const hold = async (route) => {
    if (route.request().method() === "POST")
      await new Promise((resolve) => (releaseSave = resolve));
    await route.continue();
  };
  await page.route("**/api/settings/mobile-display", hold);
  await tz.getByRole("button", { name: "应用时区", exact: true }).click();
  await expect(
    tz.getByRole("button", { name: "正在保存…", exact: true }),
  ).toBeVisible();
  await page.evaluate(() => dispatchEvent(new Event("offline")));
  await expect(tz).toContainText("联网后可修改");
  await page.evaluate(() => dispatchEvent(new Event("online")));
  await expect(tz).not.toContainText("联网后可修改");
  releaseSave();
  await expect(
    tz.getByRole("button", { name: "应用时区", exact: true }),
  ).toBeDisabled();
  await page.unroute("**/api/settings/mobile-display", hold);
  await close(tz);
  await page.getByRole("link", { name: /告警/, exact: false }).last().click();
  await first.locator(".alert-rule-open").click();
  await detail.getByRole("button", { name: "编辑条件", exact: true }).click();
  await editor.getByRole("button", { name: "更多设置", exact: true }).click();
  await expect(editor.locator("#alert-expiry")).toHaveValue("2026-11-30T19:00");
  await editor.locator("#alert-expiry").fill("2027-03-14T02:30");
  await expect(editor).toContainText("该时区不存在此时间");
  await editor.locator("#alert-expiry").fill("2027-11-07T01:30");
  await expect(editor).toContainText("该时间出现两次");
  await editor.getByRole("button", { name: /使用 UTC-4/ }).click();
  await expect(editor).not.toContainText("该时间出现两次");
  await shot("expiry-dst-explicit");
  await editor.getByRole("button", { name: "关闭", exact: true }).click();
  const discard = page.getByRole("alertdialog", {
    name: "放弃本次修改？",
    exact: true,
  });
  await discard.getByRole("button", { name: "放弃修改", exact: true }).click();

  const proof = {
    passed: true,
    checks: [
      "exact series identity and wrong-source rejection",
      "same ticker listener deduplication",
      "live SSE update and stale state",
      "five/three/two digit precision and fractional pip typography",
      "UTC+8 default and failed-save preservation",
      "UTC persistence and unchanged expiry instant",
      "save spanning offline/reconnect releases busy state",
      "DST gap rejects input and fold requires explicit offset",
      "375/412 light/dark 100/150% snapshots",
    ],
    displayWrites: displayWrites.map((x) => x.timezone),
    errors,
  };
  assert.deepEqual(errors, []);
  fs.writeFileSync(
    path.join(out, "checks.json"),
    JSON.stringify(proof, null, 2),
  );
  console.log(JSON.stringify(proof, null, 2));
};
