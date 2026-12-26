const fixture = require("./mobile-chart.browser.cjs");
const { chromium, expect } = require("@playwright/test");
const fs = require("node:fs");
const id = fixture.ticker.slice(4),
  revision_id = "b".repeat(64),
  calendar = "utc0";
const source = { composite_id: id, revision_id, calendar };
const steps = {
  M1: 60000,
  M5: 300000,
  H1: 3600000,
  H4: 14400000,
  D1: 86400000,
};
const account = {
  id: "fixture-demo",
  identity: {
    environment: "demo",
    broker: "Fixture",
    server: "demo",
    login: "0000",
    currency: "USD",
  },
  plans: [],
  blockers: [],
  enabled: true,
  observed_at: Date.now(),
  exit_sources: { EURUSD: source },
  snapshot: {
    complete: true,
    broker_online: true,
    ea_online: true,
    trading_allowed: true,
    captured_at: Date.now(),
    instruments: [
      {
        symbol: "EURUSD",
        version: "1",
        lot_min: "0.01",
        lot_max: "10",
        lot_step: "0.01",
        tick_size: "0.01",
        tick_value: "1",
      },
    ],
    orders: [
      {
        ticket: "12",
        order_type: "buy",
        status: "position",
        symbol: "EURUSD",
        lots: "0.1",
        open_price: "100",
        sl: "99",
        tp: "101",
      },
    ],
  },
};
const now = Date.now();
function bars(frame, n = 500, before = now) {
  const step = steps[frame],
    end = Math.floor(before / step) * step;
  return Array.from({ length: n }, (_, i) => {
    const start = end - (n - i) * step,
      x = start / step,
      close = 100 + Math.sin(x / 13) * 1.2 + Math.sin(x / 4) * 0.25,
      open = close + Math.sin(x * 2) * 0.15;
    return {
      start,
      end: start + step,
      open: open.toFixed(2),
      high: (Math.max(open, close) + 0.12).toFixed(2),
      low: (Math.min(open, close) - 0.12).toFixed(2),
      close: close.toFixed(2),
      complete: true,
      revision: 1,
      source_confirmed: true,
      time_closed: true,
    };
  });
}
const catalog = {
  SMA: {
    label: "SMA 简单均线",
    pane: "main",
    params: { period: 20 },
    parameter_schema: {
      period: { type: "integer", min: 1, max: 200, default: 20 },
    },
    series: [{ key: "value", type: "line" }],
    version: "1",
  },
};
const out = process.env.MOBILE_CHART_OUTPUT || "/tmp/mw-light-chart";
async function run(test) {
  fs.mkdirSync(out, { recursive: true });
  const hooks = { account, bars, source, catalog, streams: [], subs: [], out };
  fixture.login();
  fixture.mock = async (url, q, json, res) => {
    const path = url.pathname;
    if (hooks.handle && (await hooks.handle(path, q, json, url, res)))
      return true;
    if (path === "/api/advanced-charts/catalog") json(catalog);
    else if (path === "/api/market-data/series/page")
      json({
        items: [
          {
            ticker: "MWC:" + "c".repeat(64),
            series_kind: "composite",
            source: "composite",
            symbol: "USDCAD",
            name: "USDCAD",
            created: true,
          },
        ],
        has_more: false,
      });
    else if (path === "/api/market-data/center/dataset-summaries")
      json({ items: [], total: 0 });
    else if (path === "/api/market-data/resolve")
      json({
        symbol: q.instrument === id ? "EURUSD" : "USDCAD",
        series_kind: "composite",
        source: "composite",
        source_display: "自建行情",
        name: "自建",
        precision: 2,
        calendar,
        frames: Object.keys(steps),
        created: true,
        stream: true,
      });
    else if (path === "/api/charts/stream/subscribe") {
      hooks.subs.push(q);
      json({ ok: true });
    } else if (path === "/api/charts/stream/events") {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.write("event: heartbeat\ndata: {}\n\n");
      hooks.streams.push(res);
      const heartbeat = setInterval(
        () => res.write("event: heartbeat\ndata: {}\n\n"),
        3000,
      );
      res.once("close", () => clearInterval(heartbeat));
    } else if (path === "/api/trading/accounts/summary")
      json({ items: [account] });
    else if (path === "/api/trading/state") json(account);
    else if (path === "/api/market-data/composites/" + id + "/chart")
      json({
        ...source,
        bars: bars(
          url.searchParams.get("timeframe"),
          512,
          +url.searchParams.get("before"),
        ),
      });
    else if (
      [
        "/api/charts/data",
        "/api/charts/history-loads",
        "/api/charts/reserve",
      ].includes(path)
    ) {
      const c = q.query || q,
        frame = c.timeframe;
      const rows = bars(
        frame,
        Math.min(c.limit || 500, 500),
        c.before ? Math.min(now, c.before + steps[frame] - 1) : now,
      );
      const indicators = (c.indicators || []).map((spec) => ({
        ...spec,
        series: [
          {
            key: "value",
            values: rows.map((b) => ({ time: b.start, value: +b.close })),
          },
        ],
      }));
      const result = {
        ...source,
        composite_id: c.instrument,
        symbol: c.instrument === id ? "EURUSD" : "USDCAD",
        basis: "bid",
        timeframe: frame,
        precision: 2,
        bars: rows,
        series_kind: "composite",
        has_more: false,
        pending: [],
        input_revision: 1,
        as_of: now,
        indicators,
      };
      json(
        path.endsWith("history-loads")
          ? { load: { id: "fixture-load", state: "ready", pages: 1 }, result }
          : result,
      );
    } else return false;
    return true;
  };
  await new Promise((r) => fixture.server.listen(0, "127.0.0.1", r));
  const base = "http://127.0.0.1:" + fixture.server.address().port;
  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
  });
  const errors = [];
  async function create() {
    const p = await browser.newPage({
      viewport: { width: 375, height: 812 },
      isMobile: true,
      hasTouch: true,
      serviceWorkers: "block",
    });
    p.on("pageerror", (e) => errors.push(e.message));
    await p.goto(base + "/m/more");
    await expect(p.getByRole("navigation", { name: "主导航" })).toBeVisible();
    return p;
  }
  async function seed(p, engine = "light", study = false) {
    await p.evaluate(
      ({ engine, ticker, study }) =>
        new Promise((resolve, reject) => {
          const x = indexedDB.open("mw-mobile");
          x.onsuccess = () => {
            const db = x.result,
              t = db.transaction("records", "readwrite");
            for (const [name, value] of Object.entries({
              "chart-engine-v1": engine,
              "chart-selection": ticker,
              "light-chart-layout-v1": {
                frame: "H1",
                favorites: ["H1", "H4", "D1"],
                volume: false,
                studies: study
                  ? [
                      {
                        name: "SMA",
                        params: { period: 20 },
                        inputs: {},
                        id: "fixture",
                      },
                    ]
                  : [],
              },
            })) {
              t.objectStore("records").put({ value, readAt: Date.now() }, [
                location.origin,
                "admin",
                1,
                name,
              ]);
            }
            t.oncomplete = () => {
              db.close();
              resolve();
            };
            t.onerror = () => reject(t.error);
          };
        }),
      { engine, ticker: fixture.ticker, study },
    );
  }
  try {
    await test({ ...fixture, base, create, seed, hooks, errors });
  } finally {
    await browser.close();
    fixture.server.closeAllConnections();
    fixture.server.close();
  }
}
module.exports = { run };
