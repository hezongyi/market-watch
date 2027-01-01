// Offline preview. Render the mobile EntryChart SVG at build time; no application runtime is published.
const fs = require("node:fs"),
  path = require("node:path"),
  assert = require("node:assert/strict");
const { createElement } = require("react"),
  { renderToStaticMarkup } = require("react-dom/server");
const scenes = require("./scenes.cjs");
const read = (file) => fs.readFileSync(file, "utf8");
const trading = path.resolve("../../../web/src/mobile/trading");
async function build() {
  const { outputFiles } = await require("esbuild").build({
    stdin: {
      contents: 'export { Plot } from "./EntryChart"; export { palette } from "../candlePalette";',
      resolveDir: trading,
    },
    platform: "node",
    format: "cjs",
    bundle: true,
    write: false,
    external: ["react", "react/*", "react-dom", "react-dom/*"],
    nodePaths: [path.dirname(path.dirname(require.resolve("react/package.json")))],
    loader: { ".css": "empty" },
    jsx: "automatic",
    plugins: [
      {
        name: "preview-plot",
        setup(b) {
          b.onLoad({ filter: /\/EntryChart\.tsx$/ }, ({ path }) => {
            // Only extend the input levels. Keep the actual plot geometry, label placement and trend projection.
            const src = read(path);
            const extended = src.replace(
              /const levels = \[[\s\S]+?\]\s*\.filter\(\(l\) => l.price/,
              "const levels = preview.planLevels.filter((l) => l.price",
            );
            assert(extended.includes("preview.planLevels"));
            return { contents: extended + "\nexport { Plot }", loader: "tsx" };
          });
          b.onResolve({ filter: /^\./ }, (a) => {
            const f = path.resolve(a.resolveDir, a.path);
            for (const ext of [".tsx", ".ts"])
              if (fs.existsSync(f + ext)) return { path: f + ext, sideEffects: false };
          });
        },
      },
    ],
  });
  const mod = { exports: {} };
  new Function("module", "require", outputFiles[0].text)(mod, require);
  const { Plot, palette } = mod.exports;
  const scheme = (light) => palette({ id: 0, bg: 0, reverse: false }, light);
  function colors(light) {
    const p = scheme(light);
    return "--paper:" + p.paper + ";--rise:" + p.up.fill + ";--fall:" + p.down.fill + ";--grid:" + p.grid;
  }
  function svg(scene, large) {
    if (!scene.q)
      return (
        '<div class="empty">暂无可用 K 线<br>挂价 ' +
        scene.order.toFixed(5) +
        " · 止损 " +
        scene.sl.toFixed(5) +
        "</div>"
      );
    const props = chartData(scene);
    let markup = renderToStaticMarkup(
      createElement(Plot, { ...props, large: large || props.preview.planLevels.length > 5, stopFrame: scene.frame }),
    );
    const p = scheme(false);
    for (const [hex, name] of [
      [p.paper, "paper"],
      [p.grid, "grid"],
      [p.up.fill, "rise"],
      [p.down.fill, "fall"],
    ])
      markup = markup.replaceAll(hex, "var(--" + name + ")");
    return markup.replace("已收盘 K 线与入场参考价", "虚构 K 线与全计划价位");
  }
  const charts = scenes
    .map((s) =>
      [false, true]
        .map((zoom) => '<template id="plot-' + s.id + (zoom ? "-zoom" : "") + '">' + svg(s, zoom) + "</template>")
        .join(""),
    )
    .join("");
  const css = read(path.join(trading, "plan-overview.css"));
  const card =
    css.slice(0, css.indexOf("  .row {")) + css.slice(css.indexOf("\n.hero {"), css.indexOf("  @container")) + "\n}";
  assert(card.includes(".focusTitle") && card.includes(".metrics strong"));
  const page = read("preview.html")
    .replace("/* shared */", card + "\nbody{" + colors(false) + "}body.light{" + colors(true) + "}")
    .replace("<!-- charts -->", charts)
    .replace(/\/\* fixtures \*\/\s*\[\]/, JSON.stringify(scenes));
  fs.writeFileSync(process.argv[2] || "/out/index.html", page);
}
function chartData(s) {
  const planLevels = [];
  function line(label, price, color = "accent") {
    if (price) planLevels.push({ label, price, color: "var(--" + color + ")" });
  }
  if (s.entry === s.sl && s.sl) line("保本", s.entry, "up");
  else {
    line(s.split ? "均价" : s.order === s.entry ? "成交" : "入场", s.entry, "muted");
    if (s.split) {
      line("止损①", 1.1025, "down");
      line("止损②", 1.102, "down");
    }
    line(s.gap ? "止损*" : s.before ? "拟止损" : "止损", s.sl, "down");
  }
  if (s.order !== s.entry) line(s.unknown ? "原挂" : "已挂", s.order);
  for (const [name, price] of s.levels || []) line(name, price);
  if (!s.flat) line(s.stale ? "上次" : s.side, s.q, "text");
  const N = 36,
    direction = s.dir === "空" || s.id === "limit" ? -1 : 1;
  const start = s.trend ? s.order + 0.00045 : (s.entry ?? s.q - direction * 0.001);
  const points = [];
  let last = start;
  const bars = Array.from({ length: N }, (_, i) => {
    const t = i / (N - 1);
    const swing = 0.00045 * Math.sin(t * 17) + 0.00019 * Math.sin(t * 38) + 0.00012 * Math.cos(t * 95);
    let close = start + (s.q - start) * t + Math.sin(t * Math.PI) * swing;
    if (s.trend) {
      const cap = s.order + 0.000045 * (N - 1 - i);
      const wave = (1 - Math.cos(((i - 3) * Math.PI) / 9)) / 2;
      close = cap - 0.00032 - 0.00186 * wave - 0.00015 * Math.sin(i * 1.83);
      if (i === 3 || i === 21) close = cap - 0.00021;
      if (i > 31) close = s.q - (35 - i) * 0.000105 + 0.00014 * Math.sin(i * 3);
    }
    if (s.low) close = Math.max(s.low + 0.00017, close);
    if (i === N - 1) close = s.q;
    const bar = {
      start: Date.UTC(2026, 11, 29, i),
      open: last,
      close,
      high: Math.max(close, last) + 0.00008 + 0.00009 * Math.abs(Math.cos(i * 2)),
      low: Math.min(close, last) - 0.00006 - 0.00008 * Math.abs(Math.sin(i * 2)),
    };
    if (s.low && i === N - 3) bar.low = s.low;
    last = close;
    return bar;
  });
  if (s.trend) {
    for (const [i, b] of bars.entries()) {
      const cap = s.order + 0.000045 * (35 - i);
      b.high = Math.min(b.high, cap - 0.00006);
      if (i === 3 || i === 21) {
        b.high = cap;
        points.push({ start: b.start, price: cap.toFixed(6), field: "high" });
      }
      b.open = Math.min(b.high - 0.00006, b.open);
      b.close = Math.min(b.high - 0.00006, b.close);
      b.low = Math.min(b.low, b.open - 0.00006, b.close - 0.00006);
    }
  }
  for (const b of bars) assert(b.high >= Math.max(b.open, b.close) && b.low <= Math.min(b.open, b.close));
  return { bars, preview: { planLevels, digits: 5 }, points: s.trend ? points : undefined };
}
build().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
