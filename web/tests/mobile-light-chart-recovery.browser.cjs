const { run } = require("./chart-fixture.cjs");
const { expect } = require("@playwright/test");
const assert = require("node:assert/strict");
run(async ({ hooks, create, seed, base, errors }) => {
  const p = await create();
  p.setDefaultTimeout(12000);
  const button = (name) => p.getByRole("button", { name, exact: true });
  const chart = () => p.goto(base + "/m/chart");
  await seed(p);
  let fault = "empty";
  hooks.handle = async (path, q, json) => {
    if (path != "/api/charts/data" || !fault) return false;
    if (fault === "slow") {
      fault = null;
      await new Promise((r) => setTimeout(r, 1500));
      return false;
    }
    json({
      ...hooks.source,
      timeframe: q.timeframe,
      bars: fault === "empty" ? [] : hooks.bars(q.timeframe),
      composite_id:
        fault === "wrong" ? "f".repeat(64) : hooks.source.composite_id,
    });
    return true;
  };
  await chart();
  await expect(p.getByText("暂无可显示的行情")).toBeVisible();
  fault = "wrong";
  await button("重试").click();
  await expect(p.getByText("行情版本已变化，请刷新图表")).toBeVisible();
  await expect(p.locator(".lc-surface")).toHaveCount(0);
  fault = "slow";
  await button("重试").click();
  await expect.poll(() => fault).toBeNull();
  await button("H4").click();
  await expect(p.locator(".lc-quotes")).toHaveAttribute("data-stale", "false");
  await p.waitForTimeout(1700);
  await expect(button("H4")).toHaveAttribute("aria-pressed", "true");
  await p.evaluate(
    () =>
      new Promise((resolve) => {
        const x = indexedDB.open("mw-mobile");
        x.onsuccess = () => {
          const db = x.result,
            t = db.transaction("records", "readwrite");
          t.objectStore("records").put(
            { value: { frame: 42 }, readAt: Date.now() },
            [location.origin, "admin", 1, "light-chart-layout-v1"],
          );
          t.oncomplete = () => {
            db.close();
            resolve();
          };
        };
      }),
  );
  await p.reload();
  await expect(button("重置轻量布局")).toBeVisible();
  await button("用专业图打开").click();
  await p.getByRole("button", { name: /返回轻量图/ }).click();
  await button("重置轻量布局").click();
  await expect(p.locator(".lc-quotes")).toHaveAttribute("data-stale", "false");
  const tap = async (name) => button(name).click();
  await tap("画线");
  await tap("水平线");
  await tap("高");
  await tap("保存水平线");
  await tap("画线");
  const saved = p.locator(".lc-list .lc-grow").filter({ hasText: "水平线" });
  const price = await saved.innerText();
  await saved.click();
  await tap("低");
  await tap("取消画线");
  if (await button("放弃").isVisible()) await tap("放弃");
  await tap("画线");
  assert.equal(await saved.innerText(), price);
  await tap("删除画线");
  await tap("删除");
  await expect(button("删除画线")).toHaveCount(0);
  await p.reload();
  await expect(p.locator(".lc-quotes")).toHaveAttribute("data-stale", "false");
  await tap("画线");
  await expect(button("水平线")).toBeVisible();
  await expect(button("删除画线")).toHaveCount(0);
  await p.evaluate(() =>
    dispatchEvent(new Event("mw-mobile-back", { cancelable: true })),
  );
  let revision = 1;
  const a = hooks.account,
    order = a.snapshot.orders[0];
  hooks.handle = async (path, q, json, url) => {
    if (path === "/api/trading/state") {
      if (revision === 4) {
        json({ detail: "不可访问" }, 403);
        return true;
      }
      const second = url.searchParams.get("order_offset") === "1";
      const orders =
        revision !== 2
          ? second
            ? [
                {
                  ...order,
                  ticket: "13",
                  status: "pending",
                  order_type: "buy_limit",
                  sl: "0",
                  tp: "0",
                },
              ]
            : [order]
          : [{ ...order, lots: "0.04", sl: "99.5" }];
      json({
        ...a,
        generation: revision === 3 && second ? 4 : revision,
        page: {
          orders_total: revision !== 2 ? 2 : 1,
          next_order_offset: !second && revision !== 2 ? 1 : null,
          snapshot: "v",
          group_cursors: { watching: "plans" },
        },
        snapshot: { ...a.snapshot, orders },
      });
      return true;
    }
    if (path === "/api/trading/plans/summary") {
      json({
        page: { snapshot: "v", cursor: null },
        plans:
          revision !== 2
            ? [
                {
                  id: "second",
                  account_id: a.id,
                  approved_spec: {
                    management_rules: { symbol: "EURUSD" },
                    steps: [],
                    title: "分页目标",
                  },
                  workflow: {
                    group: "watching",
                    next: [
                      { module: "exit", trigger_price: "102", condition: {} },
                    ],
                  },
                },
              ]
            : [],
      });
      return true;
    }
    return false;
  };
  await button("图表工具").click();
  await p
    .getByRole("button", { name: /交易图层/ })
    .first()
    .click();
  await p
    .getByRole("button", { name: /Fixture/ })
    .first()
    .click();
  await button("显示持仓、挂单和计划").click();
  await p.locator(".lc-account").click();
  await expect(p.getByText(/分页目标/)).toBeVisible();
  await expect(p.getByText(/挂单多 100/)).toBeVisible();
  revision = 2;
  await expect(p.getByText(/券商止损 99.50/)).toBeVisible({ timeout: 20000 });
  await expect(p.getByText(/挂单多 100|分页目标/)).toHaveCount(0);
  await expect(p.getByText(/多均价/)).toContainText("0.04 手");
  revision = 3;
  await expect(p.getByText(/账户正在更新/))
    .toBeVisible({ timeout: 25000 })
    .catch(async (e) => {
      console.error(await p.locator("body").innerText());
      throw e;
    });
  await expect(p.getByText(/多均价|挂单多|分页目标|券商止损/)).toHaveCount(0);
  revision = 4;
  await expect(p.locator(".lc-account")).toHaveCount(0, { timeout: 25000 });
  await expect(p.getByText(/分页目标|0000/)).toHaveCount(0);
  assert.deepEqual(errors, []);
  console.log(
    "Empty history, wrong source, late response, corrupt layout temporary fallback, paginated orders, partial close, cancellation and revised stop passed",
  );
}).catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
