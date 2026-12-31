const { chromium } = require("@playwright/test");
const assert = require("node:assert/strict");
(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME });
  try {
    const page = await browser.newPage({
      viewport: { width: 1366, height: 950 },
      isMobile: true,
      hasTouch: true,
    });
    page.setDefaultTimeout(2800);
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    page.on("console", (m) => {
      if (m.type() === "error") errors.push(m.text());
    });
    page.on("request", (r) => {
      if (r.resourceType() !== "document" && /^https?:/.test(r.url())) errors.push(r.url());
    });
    const base = process.argv[2] || "file:///out/index.html";
    const ui = (s) => page.locator(".device > article " + s);
    const shot = async (name) => page.screenshot({ path: "/out/" + name + ".png" });
    const scene = async (s) => {
      assert.deepEqual(errors, []);
      await page.locator(".bar select").selectOption(s);
      await page.locator('[data-screen="' + s + '"]').waitFor();
    };
    const click = (t) =>
      t.startsWith("演示")
        ? page.locator(".simulator").getByText(t, { exact: true }).click()
        : page.locator(".device > article").getByText(t, { exact: true }).first().click();
    const label = (t) => page.locator(".device > article").getByLabel(t, { exact: true });
    const text = async (t) => assert.ok((await page.locator(".device > article").innerText()).includes(t), t);
    const check = async (name) => {
      // The lamp draws an animated halo. Measure the enclosing heading for overflow.
      const overflow = await page.evaluate(() =>
        [...document.querySelectorAll("body,main,article,article *")]
          .filter(
            (el) =>
              el.clientWidth &&
              el.scrollWidth > el.clientWidth + 1 &&
              el.tagName !== "INPUT" &&
              !el.matches(".trading-connection-lamp"),
          )
          .map((el) => [el.tagName, el.className, el.scrollWidth, el.clientWidth]),
      );
      assert.deepEqual(overflow, [], name + " " + JSON.stringify(overflow));
    };
    const history = async (...facts) => {
      await click("过程记录");
      for (const fact of facts) await text(fact);
      await label("返回").click();
    };
    const startNew = async () => {
      await label("新建计划").click();
      await click("新建计划");
    };
    const checkClosedTickets = async () => {
      await click("查看订单");
      assert.equal(await ui("section").getByText("已平仓", { exact: true }).count(), 3);
      await label("返回").click();
    };
    await page.goto(base);
    await ui(".plan").first().waitFor();
    assert.equal(await ui(".plan").count(), 5);
    await shot("desktop");
    await click("持仓 4");
    assert.equal(await ui(".plan").count(), 4);
    await click("挂单 1");
    assert.equal(await ui(".plan").count(), 1);
    await click("全部 5");
    await page.locator("nav button").nth(1).click();
    await shot("desktop-form");
    const expected = {
      checking: "缺少最近一根 H1",
      list: "OMS 值守正常",
      rolling: "原挂单仍可能成交",
      missed: "未发现成交，缺少完整 Bid 证据",
      notice: "外部通知不可用",
      refused: "1 票被拒",
      edit: "初始止损",
      review: "15.48 USD",
      waiting: "已确认 3 票",
      partial: "仍挂 0.04 手",
      weighted: "止损均价 1.06425",
      coverage: "止盈覆盖 0.06 / 0.10 手",
      missing: "1/3 票无止损 · 0.03 手",
      staggered: "分票改价中",
      held: "券商止损已核实",
      safe: "已移至各自开仓价",
      offline: "当前保护未知",
      unknown: "保本修改回执缺失",
      closed: "无未决指令",
    };
    const values = (root = page.locator(".device > article")) => root.locator(".avgs b").allTextContents();
    const summaries = {
      weighted: ["1.06239", "1.06425", "1.05890"],
      coverage: ["1.06239", "1.06425", "1.05950"],
      missing: ["1.06239", "缺止损", "1.05890"],
      staggered: ["1.06256", "1.06500", "—"],
      partial: ["1.06250", "1.06500", "—", "1.06250", "1.06500", "—"],
      waiting: ["1.06250", "1.06500", "—"],
      held: ["1.06250", "1.06500", "—"],
      offline: [],
      unknown: [],
      closed: [],
      checking: [],
    };
    let count = 0;
    for (const width of [390, 320, 375, 412])
      for (const light of [false, true])
        for (const big of [false, true]) {
          await page.setViewportSize({ width, height: width === 320 ? 568 : 844 });
          await page.goto(base + "?" + (big ? "big&" : "") + (light ? "light" : "dark"));
          await page.locator("[data-screen=list]").waitFor();
          for (const [s, t] of Object.entries(expected)) {
            if (s === "list") await page.goto(base + "?" + (big ? "big&" : "") + (light ? "light" : "dark"));
            await scene(s);
            await text(t);
            await check(s + " " + width + " " + big);
            count++;
            if (summaries[s]) assert.deepEqual(await values(), summaries[s], s);
            if (s === "list") assert.deepEqual(await values(ui(".plan").nth(2)), summaries.weighted);
            if (width === 390 && !big) await shot(s + (light ? "-light" : ""));
            if (s === "list") {
              await text("MT4 模拟");
              await label("新建计划").click();
              await text("已有持仓");
              assert.equal(await ui(".trading-entry-row").count(), 2);
              await check("新建菜单");
              if (width === 390 && !big && !light) await shot("create");
              await click("已有持仓");
              await text("没有可接管的持仓");
              await click("返回新建菜单");
              await label("关闭").click();
              assert.equal(await ui(".plan").count(), 5);
            }
            if (s === "closed") {
              await text("已实现净盈亏");
              await text("17.52");
              await ui(".plan-history-order").first().click();
              await text("1.05950");
              await check("平仓记录");
              await label("返回").click();
              await text("已实现净盈亏");
            }
            if (["weighted", "missing", "coverage", "staggered", "partial"].includes(s)) {
              await ui(".totals").click();
              await check(s + "逐票");
              assert.deepEqual(await values(), summaries[s]);
              await label("返回").click();
              if (s === "staggered") {
                await click("查看趋势线");
                await check("异价挂单逐票距离");
                await text("1.06270 · 距触发 11.0 pip");
                await text("1.06250 · 距触发 13.0 pip");
                await label("返回").click();
              }
              await label("返回").click();
              await check(s + "列表");
              assert.deepEqual(await values(ui(".plan").first()), summaries[s]);
              if (s === "missing") {
                await text("需要处理");
                await text("1/3 票无止损");
              }
              if (s === "coverage") await text("止盈覆盖 0.06 / 0.10 手");
            }
            if (s === "held") {
              for (const [link, sel, word] of [
                ["过程记录", ".plan-event-row", "版本 1"],
                ["交易思路与版本", ".plan-versions summary", "初始止损"],
                ["查看持仓 · 3", ".oms-holdings summary", "有效止损"],
              ]) {
                await click(link);
                await check(link + "父页");
                if (width === 390 && !big && !light)
                  await shot(
                    link === "过程记录" ? "timeline" : link === "交易思路与版本" ? "versions" : "holdings",
                  );
                await ui(sel).first().click();
                await text(word);
                await check(link);
                if (link === "过程记录") await label("返回").click();
                await label("返回").click();
              }
              await click("保护");
              await check("展开规则");
              await text("实际成交价");
              await click("保护");
            }
            if (s === "waiting") {
              await label("计划管理").click();
              await check("计划管理抽屉");
              if (width === 390 && !big && !light) await shot("more");
              await label("关闭").click();
              await click("查看趋势线");
              await text("券商实际挂单价");
              await check("趋势线");
              await label("返回").click();
            }
            if (s === "edit") {
              await label("编辑计划名称").click();
              await check("名称抽屉");
              if (width === 390 && !big && !light) await shot("name");
              await page.keyboard.press("Escape");
              assert.equal(await ui("dialog[open]").count(), 0);
              assert.deepEqual(await ui(".plan-rule-copy strong").allTextContents(), [
                "入场",
                "保护",
                "加仓",
                "平仓",
              ]);
              assert.ok(await ui('[data-module="add"] button').isDisabled());
              await text("暂不开放");
              for (const [name, control] of [
                ["保护", "到价移至保本"],
                ["平仓", "固定止盈"],
              ]) {
                await click(name);
                await text(control);
                assert.equal(await ui("[role=switch]").getAttribute("aria-checked"), "false");
                await click(control);
                await check("展开" + name);
                if (width === 390 && !big)
                  await shot((name === "保护" ? "protect" : "exit") + (light ? "-light" : ""));
              }
              await click("入场");
              await check("入场");
              await text("下单份数");
              await text("Sell Stop");
              assert.equal(await ui(".plan-editor-trigger[aria-expanded=true]").count(), 1);
              await click("执行限制");
              await text("最大提交点差");
              await check("执行限制");
              assert.doesNotMatch(
                await ui(".plan-editor").innerText(),
                /回撤捕捉|指定价格|ATR|允许有限追入|收盘确认|套用模板|添加加仓/,
              );
              await label("调整锚点").click();
              await check("chart");
              if (width === 390 && !big && !light) await shot("chart");
              await click("使用这条趋势线");
            }
            if (s === "unknown") {
              await click("核对原指令");
              await check("tickets");
              await text("DEMO-07");
              if (width === 390 && !big && !light) await shot("tickets");
              await label("返回").click();
            }
          }
        }
    await page.goto(base);
    await ui(".health button").click();
    await text("账户桥接");
    await text("快照完整");
    await text("通道正常");
    await startNew();
    await text("15.48 USD");
    assert.equal(await ui("[role=switch][aria-checked=true]").count(), 0);
    await click("入场");
    await label("总手数").fill("0.02");
    await text("实际 2 份");
    await text("5.16 USD");
    await label("总手数").fill("0.05");
    await text("0.01 + 0.02 + 0.02");
    await label("初始止损").fill("1.05");
    assert.ok(await ui(".primary").isDisabled());
    await label("初始止损").fill("1.06500");
    await click("平仓");
    await click("固定止盈");
    await click("保护");
    await click("到价移至保本");
    await click("入场");
    assert.equal(await label("总手数").inputValue(), "0.05");
    await ui(".link").first().click();
    await click("H4");
    await label("锚点1").selectOption("13");
    await click("使用这条趋势线");
    await click("审阅计划");
    await text("1.05000");
    await label("返回").click();
    await click("审阅计划");
    await click("模拟批准并启动");
    await text("待券商确认");
    assert.ok(!(await page.locator(".device > article").innerText()).includes("券商已确认"));
    await click("演示挂单确认");
    await text("已确认 3 票");
    await text("H4 换柱");
    await click("演示成交");
    await click("演示保本");
    await click("演示平仓");
    await checkClosedTickets();
    await text("无未决指令");
    await click("回到列表");
    await text("已结束");
    await scene("edit");
    await label("品种").selectOption("USDCAD");
    await click("做多");
    await text("1.44620");
    await text("Buy Stop");
    await click("审阅计划");
    await text("未启用");
    await click("模拟批准并启动");
    await click("演示挂单确认");
    await click("演示成交");
    await text("固定止损");
    await click("演示平仓");
    await checkClosedTickets();
    await scene("checking");
    await click("演示行情恢复");
    await history("行情已补齐");
    await click("演示挂单确认");
    await history("缺少 09:00");
    await text("已确认 3 票");
    await scene("partial");
    await click("演示余单成交");
    await text("持仓 3 笔");
    await history("首票成交", "余单成交 0.04");
    await scene("rolling");
    await text("1.06270");
    await click("演示改价确认");
    await history("换柱后提交改价", "改价已确认");
    await scene("offline");
    await click("演示重连成功");
    await text("等待保本");
    await history("账户连接中断", "已恢复值守");
    await scene("unknown");
    await click("演示核实成功");
    await history("未收到回执", "核对原指令及最新");
    await scene("partial");
    await click("演示保本");
    assert.deepEqual(await values(), ["1.06250", "1.06250", "—", "1.06250", "1.06500", "—"]);
    await click("演示余单成交");
    await text("1 笔已保本");
    await click("查看持仓 · 3");
    await ui(".oms-holdings footer button").nth(1).click();
    await text("本票独立等待");
    await label("返回").click();
    await label("返回").click();
    await click("演示保本");
    await text("已移至各自开仓价");
    await click("查看持仓 · 3");
    await ui(".oms-holdings footer button").first().click();
    await text("1.06250 · 已保本");
    await label("返回").click();
    await ui(".oms-holdings footer button").nth(1).click();
    await text("1.06248 · 已保本");
    await label("返回").click();
    await label("返回").click();
    await click("演示平仓");
    await checkClosedTickets();
    await scene("partial");
    await click("演示止损");
    await text("仍挂 0.04");
    await label("计划管理").click();
    await click("撤销剩余挂单");
    await text("0.04 手挂单");
    await click("模拟确认撤销剩余挂单");
    await text("余单 0 票");
    await scene("partial");
    await label("计划管理").click();
    await click("撤销剩余挂单");
    await click("模拟确认撤销剩余挂单");
    await text("0.02 手");
    await history("继续管理持仓");
    await scene("waiting");
    await label("计划管理").click();
    await click("调整计划");
    await click("H4");
    await click("审阅调整");
    await text("原版仍生效");
    await text("原版 v1 · H1");
    await text("本次 v2 · H4");
    await click("模拟确认调整");
    await history("应用修改");
    await click("交易思路与版本");
    await text("v2");
    await ui(".plan-versions button").first().click();
    await text("版本 1");
    await text("H1 · 0.06 手");
    await label("返回").click();
    await text("版本记录");
    await label("返回").click();
    await text("H4 换柱");
    await label("计划管理").click();
    await click("撤销入场");
    await click("模拟确认撤销入场");
    await text("撤销已核实");
    await scene("held");
    await click("调整计划");
    await label("持仓止损").fill("1.06400");
    await click("审阅调整");
    await click("模拟确认调整");
    await text("1.06400");
    await label("计划管理").click();
    await click("手动平仓");
    await click("模拟确认手动平仓");
    await history("已核清全部订单");
    await scene("offline");
    await click("回到列表");
    assert.equal(await ui(".plan").count(), 6);
    assert.equal(await ui(".plan").getByText("待重新核实").count(), 6);
    assert.ok(await label("新建计划").isDisabled());
    await scene("notice");
    await startNew();
    await click("审阅计划");
    await text("外部通知不可用");
    await click("模拟批准并启动");
    await click("演示挂单确认");
    await history("挂单及止损，外部通知不可用");
    await scene("unknown");
    await click("回到列表");
    await text("需要处理");
    await click("挂单 1");
    await text("需要处理");
    await text("止损待核对");
    await scene("partial");
    await label("返回").click();
    await click("持仓 5");
    await text("部分成交");
    await click("挂单 2");
    await text("部分成交");
    await click("全部 6");
    assert.equal(await ui(".plan").count(), 6);
    await scene("edit");
    await click("入场");
    await label("减少下单份数").click();
    await text("0.03 + 0.03");
    await label("增加下单份数").click();
    await text("0.02 + 0.02 + 0.02");

    await scene("partial");
    await click("调整计划");
    await label("持仓止损").fill("1.06400");
    await click("审阅调整");
    await text("不改余单");
    await click("模拟确认调整");
    assert.deepEqual(await values(), ["1.06250", "1.06400", "—", "1.06250", "1.06500", "—"]);
    await click("逐票核对");
    await text("适用版本");
    await text("v1");
    await ui(".oms-holdings footer button").first().click();
    await text("1.06400");
    await text("v2");
    await page.goto(base + "?scene=held");
    await text("等待保本");
    await page.goto(base + "?scene=waiting");
    await text("已确认 3 票");
    await page.goto(base + "?scene=edit&module=entry");
    await text("下单份数");
    await shot("entry");
    await label("编辑计划名称").click();
    await page.getByRole("textbox", { name: "计划名称", exact: true }).fill("伦敦时段空单");
    await click("完成");
    await label("总手数").fill("0.04");
    await click("保护");
    await click("到价移至保本");
    await label("保本触发价").fill("1.05800");
    await click("保存草稿");
    await text("草稿已保存至本页");
    await label("返回").click();
    assert.equal(await ui(".plan").count(), 5);
    await text("继续编辑草稿");
    await startNew();
    await text("0.06 手");
    await click("入场");
    await label("总手数").fill("0.03");
    await label("返回").click();
    await click("继续编辑");
    assert.equal(await label("总手数").inputValue(), "0.03");
    await label("返回").click();
    await click("放弃修改");
    await click("继续编辑草稿");
    await text("伦敦时段空单");
    await text("0.04 手");
    await text("1.05800");
    await click("审阅计划");
    await text("1.05800");
    await text("伦敦时段空单");
    await label("返回").click();
    await click("保护");
    await label("保本触发价").fill("1.08");
    await click("入场");
    await text("请核对");
    assert.ok(await ui(".primary").isDisabled());
    await click("保护");
    await label("保本触发价").fill("1.05800");
    await click("审阅计划");
    await click("模拟批准并启动");
    await label("返回").click();
    assert.equal(await ui(".draft-link").count(), 0);
    await text("伦敦时段空单");
    await scene("weighted");
    await click("演示部分平仓");
    await text("持仓 0.08 手");
    const reduced = ["1.06241", "1.06406", "1.05913"];
    assert.deepEqual(await values(), reduced);
    await ui(".totals").click();
    assert.deepEqual(await values(), reduced);
    await ui(".oms-holdings footer button").nth(2).click();
    await text("#70403 · 0.02 手");
    await text("1.05800 · 已核实");
    await label("返回").click();
    await label("返回").click();
    await label("返回").click();
    assert.deepEqual(await values(ui(".plan").first()), reduced);
    await scene("staggered");
    await click("演示改价确认");
    assert.deepEqual(await values(), summaries.waiting);
    await scene("partial");
    await click("演示止损");
    assert.deepEqual(await values(), summaries.waiting);
    await scene("missing");
    await ui(".totals").click();
    await text("无止损");
    await text("#70402");
    await scene("coverage");
    await ui(".totals").click();
    await ui(".oms-holdings footer button").nth(2).click();
    await text("未设置");
    assert.deepEqual(errors, []);
    console.log("Passed", count, "scene checks plus flow, ticket, chart and desktop checks");
  } finally {
    await browser.close();
  }
})().catch((e) => {
  console.error(e);
  process.exitCode = 1;
});
