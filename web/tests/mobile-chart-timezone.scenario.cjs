const assert = require("node:assert/strict"),
  fs = require("node:fs"),
  path = require("node:path");
const { expect } = require("@playwright/test");
module.exports = async ({
  page,
  widgetReady,
  shot,
  errors,
  requests,
  getZone,
  setFailure,
}) => {
  const zone = () =>
    page.evaluate(
      () => MW_TEST_WIDGET.activeChart().getTimezoneApi().getTimezone().id,
    );
  const instance = await page.evaluateHandle(() => MW_TEST_WIDGET);
  assert.equal(await zone(), "Asia/Shanghai", "default mobile native timezone");
  const study = await page.evaluate(() =>
    MW_TEST_WIDGET.activeChart().createStudy(
      "Relative Strength Index",
      false,
      false,
      { length: 11 },
    ),
  );
  await page.getByRole("link", { name: "更多", exact: true }).click();
  await page.getByRole("button", { name: /显示时区/ }).click();
  const sheet = page.getByRole("dialog", { name: "显示时区", exact: true });
  await sheet.getByLabel("显示时区", { exact: true }).fill("UTC");
  await sheet.getByRole("radio", { name: /协调世界时/ }).check();
  await sheet.getByRole("button", { name: "应用时区", exact: true }).click();
  await expect.poll(getZone).toBe("UTC");
  await expect.poll(zone).toBe("Etc/UTC");
  await sheet.getByRole("button", { name: "关闭", exact: true }).click();
  await page.getByRole("link", { name: "图表", exact: true }).click();
  await widgetReady();
  assert(
    await page.evaluate((w) => w === MW_TEST_WIDGET, instance),
    "timezone update keeps native widget",
  );
  await instance.dispose();
  assert.equal(
    await page.evaluate(
      (id) =>
        MW_TEST_WIDGET.activeChart()
          .getStudyById(id)
          .getInputValues()
          .find((v) => v.id === "length").value,
      study,
    ),
    11,
    "study inputs retained",
  );
  await page.evaluate(() =>
    MW_TEST_WIDGET.activeChart()
      .getTimezoneApi()
      .setTimezone("America/New_York"),
  );
  await expect.poll(getZone).toBe("America/New_York");
  await page.getByRole("link", { name: "更多", exact: true }).click();
  await expect(
    page.locator(".mobile-setting-row").filter({ hasText: "显示时区" }),
  ).toContainText("UTC-5");
  await page.getByRole("link", { name: "图表", exact: true }).click();
  setFailure(true);
  await page.evaluate(() =>
    MW_TEST_WIDGET.activeChart().getTimezoneApi().setTimezone("Europe/London"),
  );
  await expect.poll(zone).toBe("America/New_York");
  assert.equal(getZone(), "America/New_York");
  setFailure(false);
  await page.reload();
  await widgetReady();
  assert.equal(await zone(), "America/New_York");
  await shot("native-timezone-reloaded");
  assert.deepEqual(
    requests.filter(
      (r) =>
        r.method === "POST" &&
        /advanced-charts\/(preferences|workspaces|native-charts)/.test(r.path),
    ),
    [],
    "no desktop preference or workspace writes",
  );
  assert.deepEqual(errors, []);
  const checks = [
    "mobile native UTC+8 default",
    "More changes native timezone in place retaining studies",
    "native timezone writes same global preference",
    "failed native save reverts chart",
    "reload restores global native zone",
    "no desktop preference writes",
  ];
  fs.writeFileSync(
    path.join(process.env.MOBILE_CHART_OUTPUT, "timezone-proof.json"),
    JSON.stringify({ checks, errors }, null, 2),
  );
  console.log(JSON.stringify({ checks, errors }));
};
