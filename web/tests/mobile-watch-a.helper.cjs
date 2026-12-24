const { expect } = require("@playwright/test");
const assert = require("node:assert/strict");
const path = require("node:path");
const fs = require("node:fs");
const preview = fs.readFileSync(
  "../docs/prototypes/mobile-watchlist-a-20261223/index.html",
  "utf8",
);
const sample = preview
  .split("const fixtures = [")[1]
  .trim()
  .split("\n")
  .slice(0, 13)
  .map((line) => JSON.parse(line.trim().slice(0, -1).replaceAll("'", '"')));
const symbols = sample.map(([code, , , , , source, native], i) =>
  native === false ? "MWP:" + code : "MWC:" + String(i + 1).padStart(64, "0"),
);
let groups = [
  { id: "first", title: "自选表", symbols: symbols.slice(0, 10) },
  { id: "stock", title: "美股", symbols: symbols.slice(10) },
];
const batches = [];
function fixture(url, body, json) {
  const p = url.pathname;
  if (p.endsWith("/preferences"))
    return json([
      {
        kind: "setting",
        name: "mw.watchlists.v1",
        revision: 1,
        content: { value: { lists: groups } },
      },
    ]);
  if (p.endsWith("/chart-alerts/page"))
    return json(
      url.searchParams.has("before")
        ? {
            items: [
              {
                id: "a",
                status: "active",
                config: {
                  series_kind: "composite",
                  instrument: symbols[1].slice(4),
                },
              },
            ],
          }
        : { items: [], next_cursor: "2" },
    );
  if (p.endsWith("/watch-identities"))
    return json(Object.fromEntries(symbols.slice(10).map((ticker, i) => [
      ticker,
      { key: "dataset:" + ticker, symbol: sample[i + 10][0], source: "yahoo", asset: i ? "etf" : "equity" },
    ])));
  if (p.endsWith("/quotes")) {
    batches.push(body.symbols.length);
    return json(
      body.symbols.map((n) => {
        const i = symbols.indexOf(n);
        if (i < 0)
          return {
            n,
            s: "ok",
            v: {
              short_name: n.slice(4),
              chp: Number(n.slice(5)) || undefined,
              lp: 20,
            },
          };
        const [
          code,
          name,
          price,
          chp,
          ,
          provider = "Dukascopy",
          custom = true,
        ] = sample[i];
        return {
          n,
          s: "ok",
          v: {
            short_name: code,
            description_base: [
              code,
              name,
              custom ? "自建" : "原生",
              provider,
            ].join(" · "),
            lp: Number(price.replace(",", "")),
            display_precision: i >= 10 ? 8 : price.split(".")[1].length,
            chp,
            delay_seconds: i === 7 ? 900 : 0,
            read_at: Date.now(),
          },
        };
      }),
    );
  }
  if (p.endsWith("/sparklines")) {
    const now = Date.now(),
      start = now - 8000000;
    return json({
      as_of: now,
      items: body.items.map(({ ticker }) => {
        const i = symbols.indexOf(ticker),
          data = sample[i] || sample[1],
          price = Number(data[2].replace(",", "")),
          prev = price / (1 + data[3] / 100),
          previous = [3, 7, 8, 9].includes(i);
        return {
          ticker,
          window_start: start,
          valid_until: now + 2000000,
          window_end: previous ? now : now + 2000000,
          timeframe: "M1",
          session: { date: new Date().toISOString().slice(0, 10), previous },
          previous_close_price: String(prev),
          points: Array.from({ length: 101 }, (_, j) => ({
            time: start + j * 80000,
            price: String(
              prev +
                (price - prev) *
                  (j / 100 +
                    0.1 * Math.sin(j * 0.6) +
                    0.19 * Math.sin(j * 0.13) +
                    0.1 * Math.cos(j * 4.5)),
            ),
          })),
          status: "partial",
        };
      }),
    });
  }
}
async function exercise(page, url, out) {
  page.setDefaultTimeout(18000);
  const click = (name) =>
    page.getByRole("button", { name, exact: true }).click();
  const rows = page.locator(".mobile-watch-row"),
    tabs = page.locator(".wa-tabs button");
  const snap = async (name) => {
    await page.waitForTimeout(650);
    await page.screenshot({ path: path.join(out, "A-" + name + ".png") });
  };
  const refresh = () =>
    page.evaluate(() =>
      dispatchEvent(new Event("mw-mobile-watchlists-changed")),
    );
  await page.setViewportSize({ width: 375, height: 812 });
  await page.goto(url);
  await expect(rows).toHaveCount(13);
  await expect(tabs).toHaveText(["全部13", "自选表10", "美股3"]);
  await expect(rows.nth(7)).toContainText("134.93", { timeout: 15000 });
  await expect(rows.nth(1).getByLabel("已有告警")).toHaveCount(1);
  for (const width of [375, 412])
    for (const theme of ["dark", "light"])
      for (const font of [14, 21]) {
        await page.setViewportSize({
          width,
          height: width === 375 ? 812 : 915,
        });
        await page.evaluate(
          ({ theme, font }) => {
            document.documentElement.style.fontSize = font + "px";
            document.querySelector(".mobile-app").dataset.theme = theme;
          },
          { theme, font },
        );
        assert(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
        );
        if (font === 14)
          assert(
            (await rows.nth(7).boundingBox()).y + 75 <=
              (await page
                .locator(".mobile-nav")
                .evaluate((el) => el.getBoundingClientRect().top)),
          );
        await snap([width, theme, font].join("-"));
      }
  await page.setViewportSize({ width: 375, height: 812 });
  await page.evaluate(() => {
    document.documentElement.style.fontSize = "14px";
    document.querySelector(".mobile-app").dataset.theme = "dark";
  });
  for (const i of [7, 8, 9]) {
    await rows.nth(i).scrollIntoViewIfNeeded();
    await expect(rows.nth(i)).toHaveAttribute("data-ticker", symbols[i]);
    await expect(rows.nth(i).locator(".mobile-watch-last-price")).toHaveText(sample[i][2]);
  }
  await page.locator(".mobile-watch-list").evaluate((el) => { el.scrollTop = 0; });
  await tabs.nth(2).click();
  await expect(rows).toHaveCount(3);
  for (const i of [0, 1, 2]) {
    await expect(rows.nth(i)).toHaveAttribute("data-ticker", symbols[i + 10]);
    await expect(rows.nth(i).locator(".mobile-watch-last-price")).toHaveText(sample[i + 10][2]);
  }
  await snap("stock");
  await tabs.first().click();
  await expect(rows).toHaveCount(13);
  await click("添加自选");
  await expect(page.getByRole("searchbox")).toBeVisible();
  await click("增强搜索");
  await expect(
    page.getByRole("button", { name: "应用", exact: true }),
  ).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("searchbox")).toBeVisible();
  await page.goBack();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(rows.first()).toHaveAttribute("data-ticker", symbols[0]);
  await rows.nth(1).press("Shift+F10");
  await click("品种详情");
  await expect(page.getByRole("dialog", { name: "行情详情" })).toContainText(
    "EURUSD",
  );
  await click("返回");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await page.route("**/market-data/composites/*", (r) =>
    r.fulfill({
      json: {
        active_revision_id: "test-revision",
        display_symbol: "EURUSD",
        source: "Dukascopy",
      },
    }),
  );
  await rows.nth(1).press("Shift+F10");
  const alertRequest = page.waitForRequest((r) =>
    r.url().endsWith("/composites/" + symbols[1].slice(4)),
  );
  const capabilities = page.waitForResponse("**/api/chart-alerts/capabilities");
  await click("创建告警");
  await (await capabilities).finished();
  await alertRequest;
  await expect(page.getByRole("dialog", { name: "设置告警" })).toContainText(
    "EURUSD",
  );
  await page.goto(url);
  await expect(rows.nth(1)).toContainText("EURUSD");
  const touch = await page.context().newCDPSession(page);
  const send = (type, ...points) =>
    touch.send("Input.dispatchTouchEvent", { type, touchPoints: points });
  await send("touchStart", { x: 180, y: 139 });
  await page.waitForTimeout(550);
  await send("touchEnd");
  await expect(page.getByRole("dialog", { name: "XAUUSD" })).toBeVisible();
  await snap("quick");
  await click("关闭");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await rows.nth(1).press("Shift+F10");
  await click("置顶 本机");
  await expect(rows.first()).toHaveAttribute("data-ticker", symbols[1]);
  await page.reload();
  await expect(rows.first()).toHaveAttribute("data-ticker", symbols[1]);
  await rows.first().press("Shift+F10");
  await click("取消置顶 本机");
  await click("管理自选");
  await snap("manage");
  const top = await page
    .locator(".mobile-tabs-slide:not([aria-hidden]) .wa-line")
    .first()
    .boundingBox();
  const tools = await page
    .locator(".mobile-tabs-slide:not([aria-hidden]) .wa-tools")
    .boundingBox();
  assert(
    top.y >= tools.y + tools.height - 1,
    "management actions do not cover the first row",
  );
  await click("多选");
  await page
    .locator(".mobile-tabs-slide:not([aria-hidden]) .wa-name")
    .nth(1)
    .click();
  await page
    .locator(".mobile-tabs-slide:not([aria-hidden]) .wa-name")
    .first()
    .click();
  await snap("multi");
  await click("移动分组");
  await click("美股");
  await click("移动");
  await expect(
    page.locator(".mobile-tabs-slide:not([aria-hidden]) .wa-name"),
  ).toHaveCount(8);
  await click("返回");
  await click("放弃修改");
  await expect(rows).toHaveCount(13);
  await expect(page.locator("[data-mobile-overlay=true]")).toHaveCount(0);
  await page.waitForTimeout(350);
  // Preserve both OS back edges and never turn a cancelled gesture into a tap.
  for (const [start, end, finish] of [
    [365, 180, "touchEnd"],
    [290, 125, "touchCancel"],
  ]) {
    await send("touchStart", { x: start, y: 220 });
    await send("touchMove", { x: end, y: 222 });
    await send(finish);
    await expect(rows).toHaveCount(13);
    await expect(page.getByRole("dialog")).toHaveCount(0);
  }
  await send("touchStart", { x: 290, y: 220 });
  await send("touchMove", { x: 130, y: 222 });
  await send("touchEnd");
  await expect(rows).toHaveCount(10);
  await send("touchStart", { x: 8, y: 220 });
  await send("touchMove", { x: 144, y: 220 });
  await send("touchEnd");
  await expect(rows).toHaveCount(10);
  await touch.send("Emulation.setSafeAreaInsetsOverride", {
    insets: { top: 32, bottom: 24 },
  });
  try {
    await expect.poll(async () =>
      (await page.getByRole("button", { name: "管理自选", exact: true }).boundingBox()).y,
    ).toBeGreaterThanOrEqual(32);
    await expect.poll(async () => {
      const box = await page.locator(".mobile-nav a").first().boundingBox();
      return box.y + box.height;
    }).toBeLessThanOrEqual(812 - 24);
    await rows.last().scrollIntoViewIfNeeded();
    await expect.poll(async () => {
      const box = await rows.last().boundingBox();
      const nav = await page.locator(".mobile-nav").boundingBox();
      return box.y + box.height - nav.y;
    }).toBeLessThanOrEqual(1);
    await snap("insets");
    await rows.first().scrollIntoViewIfNeeded();
  } finally {
    await touch.send("Emulation.setSafeAreaInsetsOverride", { insets: {} });
  }
  for (const count of [100, 101, 250]) {
    groups[0].symbols = Array.from({ length: count }, (_, i) => "MWP:S" + i);
    await refresh();
    await expect(rows).toHaveCount(count);
    await click("临时排序");
    await click("涨跌幅绝对值");
    await expect(rows.first()).toHaveAttribute(
      "data-ticker",
      "MWP:S" + (count - 1),
    );
    await expect(rows.last()).toHaveAttribute("data-ticker", "MWP:S0");
    await click("临时排序");
    await click("手动顺序");
    await expect(rows.first()).toHaveAttribute("data-ticker", "MWP:S0");
  }
  assert(Math.max(...batches) === 100 && batches.includes(50));
  await click("管理自选");
  const handle = page.getByRole("button", { name: "调整顺序 S0", exact: true });
  await expect(handle).toBeVisible();
  await page.waitForTimeout(350);
  const start = await handle.boundingBox();
  const point = { x: start.x + start.width / 2, y: start.y + start.height / 2 };
  const scroll = page.locator(".mobile-full-page .mobile-drawer-scroll").last();
  const drag = async (end) => {
    await send("touchStart", point);
    await send("touchMove", { x: point.x, y: 798 });
    await expect
      .poll(() => scroll.evaluate((el) => el.scrollTop))
      .toBeGreaterThan(250);
    await send(end);
  };
  await drag("touchCancel");
  await expect(
    page.getByRole("button", { name: "完成", exact: true }),
  ).toBeVisible();
  await scroll.evaluate((el) => (el.scrollTop = 0));
  await drag("touchEnd");
  await expect(
    page.getByRole("button", { name: "保存", exact: true }),
  ).toBeVisible();
  await expect(
    page.locator(".mobile-tabs-slide:not([aria-hidden]) .wa-name").first(),
  ).toContainText("S1");
  await page.goBack();
  await click("放弃修改");
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(rows.first()).toHaveAttribute("data-ticker", "MWP:S0");
  groups.push(
    {
      id: "long",
      title: "二十字的分组用来确认长名称可正常展示完整",
      symbols: [],
    },
    { id: "empty", title: "空组", symbols: [] },
  );
  await refresh();
  await click("选择自选分组");
  await snap("many");
  await click("空组 · 0");
  await expect(rows).toHaveCount(0);
  await snap("empty");
  console.log(
    "A fixture: 8 home variants, tabs, swipe, long-press, pin reload, browser back, detail and alert prefill, cross-screen drag/cancel, paged alert, batch discard, 100/101/250 frozen ranks, empty group",
  );
}
module.exports = { fixture, exercise };
