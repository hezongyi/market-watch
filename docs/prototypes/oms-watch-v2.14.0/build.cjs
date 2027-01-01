// Single-file review artifact. No application entry point, account, network or chart widget.
const fs = require("node:fs"),
  path = require("node:path");
const read = (file) => fs.readFileSync(file, "utf8");
const root = path.resolve(require.resolve("react/package.json"), "../..");
const trading = path.resolve("../../../web/src/mobile/trading");
async function build() {
  const result = await require("esbuild").build({
    entryPoints: ["preview.jsx"],
    bundle: true,
    write: false,
    minify: true,
    jsx: "automatic",
    metafile: true,
    target: "es2022",
    nodePaths: [root],
    alias: Object.fromEntries(
      ["react", "react-dom", "react-router-dom", "lucide-react"].map((name) => [name, path.join(root, name)]),
    ),
    define: { "process.env.NODE_ENV": '"production"' },
    loader: { ".css": "empty" },
    plugins: [
      {
        name: "offline-views",
        setup(build) {
          // Export only the built-in SVG view from EntryChart in memory, never ship the licensed widget.
          build.onLoad({ filter: /\/EntryChart\.tsx$/ }, ({ path }) => ({
            loader: "tsx",
            contents: read(path) + "\nexport { Plot as PreviewPlot };",
          }));
          build.onResolve({ filter: /^\./ }, (args) => {
            if (!args.importer.includes("/web/src/")) return;
            const f = path.resolve(args.resolveDir, args.path);
            for (const ext of [".tsx", ".ts"]) {
              if (fs.existsSync(f + ext)) return { path: f + ext, sideEffects: false };
            }
          });
        },
      },
    ],
  });
  const bundle = result.outputFiles[0].text;
  const used = Object.entries(Object.values(result.metafile.outputs)[0].inputs)
    .filter(([, v]) => v.bytesInOutput > 0)
    .map(([k]) => k);
  console.log(used.filter((k) => k.includes("/src/mobile/trading/")));
  const licenses = new Set();
  for (const input of used) {
    const i = input.lastIndexOf("node_modules/");
    if (i < 0) continue;
    const components = input.slice(i + 13).split("/");
    const dir = path.join(root, ...components.slice(0, components[0].startsWith("@") ? 2 : 1));
    if (!fs.existsSync(dir)) continue;
    const file = fs.readdirSync(dir).find((n) => /^licen[cs]e(\.\w+)?$/i.test(n));
    if (file) licenses.add(read(path.join(dir, file)));
    else console.log("Check notice:", dir);
  }
  const css = [
    "plan-overview",
    "plan-versions",
    "plan-full-page",
    "plan-holdings",
    "order-parts",
    "plan-history",
  ]
    .map((n) => read(path.join(trading, n + ".css")))
    .join("\n");
  const tradingStyles = read(path.join(trading, "trading.css"));
  const modules = tradingStyles.match(
    /\.plan-editor-modules\s*\{[\s\S]+?(?=\.trading-linked-plans\s*\{)/,
  )?.[0];
  if (!modules) throw new Error("Check the plan editor module styles");
  const fragments = [
    [".trading-entry-group, .trading-card", ".trading-full-page {"],
    [".trading-account-name {", ".trading-approval-account {"],
    [".trading-account-details { flex-wrap", '.trading-account-tags [data-kind="year"]'],
  ]
    .map(([first, after]) => {
      const start = tradingStyles.indexOf(first),
        end = tradingStyles.indexOf(after, start);
      if (start < 0 || end < 0) throw new Error("Check trading.css " + first);
      return tradingStyles.slice(start, end);
    })
    .join("\n");
  const editorStyles = modules + "\n" + read(path.join(trading, "plan-entry.css"));
  fs.writeFileSync(
    process.argv[2] || "/out/index.html",
    `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,nofollow">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'">
<title>个人盯盘助手 · MW-v2.14.0-OMS-WATCH · R6</title><link rel="icon" href="data:,">
<style>${read("preview.css")}\n${css}\n${fragments}\n:where(.plan-body:has(.plan-entry-page)) {${editorStyles}}\n${read("parity.css")}</style><body><div id="root"></div><script>${bundle.replace(/<\/script/gi, "<\\/script")}</script><!--${[...licenses].join("\n").replaceAll("-->", "-- >")}--></body></html>`,
  );
}
build().catch((err) => {
  console.error(err);
  process.exitCode = 1;
});
