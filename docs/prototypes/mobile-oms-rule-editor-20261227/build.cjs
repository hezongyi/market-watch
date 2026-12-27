const fs = require("node:fs");
const path = require("node:path");
const modules = path.resolve(__dirname, "../../../web/node_modules");
const dir = (p) => path.dirname(require.resolve(p, { paths: [modules] }));
const root = (p) => (p === "lightweight-charts" ? dir(p + "/package.json") : dir(p));
const engine = root("lightweight-charts");
if (require(engine + "/package.json").version !== "5.4.0") throw Error("Check chart version");
const read = (file) => fs.readFileSync(file, "utf8");
const notices = ["lightweight-charts", "react", "react-dom", "scheduler", "lucide-react"]
  .map((p) => {
    let base = root(p);
    while (!fs.existsSync(base + "/LICENSE") && base !== path.dirname(base)) base = path.dirname(base);
    return p + "\n" + read(base + "/LICENSE");
  })
  .join("\n\n");
const js = require(require.resolve("esbuild", { paths: [modules] })).buildSync({
  entryPoints: [__dirname + "/preview.jsx"],
  bundle: true,
  write: false,
  minify: true,
  jsx: "automatic",
  nodePaths: [modules],
  target: "es2020",
  define: { "process.env.NODE_ENV": '"production"', LICENSES: JSON.stringify(notices) },
}).outputFiles[0].text;
if (!process.argv[2]) throw Error("Pass output .html path");
fs.writeFileSync(
  process.argv[2],
  `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer"><meta name="theme-color" content="#141820">
<title>交易计划 · 回撤捕捉与趋势线</title><style>${read(__dirname + "/style.css")}</style></head>
<body><div id="root"></div><script>${read(engine + "/dist/lightweight-charts.standalone.production.js")}</script><script>${js.replace(/<\/script/gi, "<\\/script")}</script></body></html>`,
);
