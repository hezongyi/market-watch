// Run with the project's installed npm dependencies. No CDN or trading API.
const fs = require("node:fs");
const path = require("node:path");
const dir = path.dirname(
  require.resolve("lightweight-charts/package.json", {
    paths: [__dirname, path.resolve(__dirname, "../../../web")],
  }),
);
const read = (file) => fs.readFileSync(path.join(__dirname, file), "utf8");
const lib = require(path.join(dir, "package.json"));
if (lib.version !== "5.4.0") throw Error("Preview requires lightweight-charts 5.4.0");
const engine = fs.readFileSync(
  path.join(dir, "dist/lightweight-charts.standalone.production.js"),
  "utf8",
);
const license = fs
  .readFileSync(path.join(dir, "LICENSE"), "utf8")
  .replaceAll("&", "&amp;")
  .replaceAll("<", "&lt;");
const html = read("index.html")
  .replace('<link rel="stylesheet" href="style.css" />', () => "<style>" + read("style.css") + "</style>")
  .replace("__LICENSE__", () => license)
  .replace(
    '<script src="lightweight-charts.standalone.production.js"></script>',
    () => "<script>" + engine + "</script>",
  )
  .replace('<script src="chart.js"></script>', () => "<script>" + read("chart.js") + "</script>");
if (html.includes("__LICENSE__") || /<(script src|link rel="stylesheet")/.test(html)) throw Error("Missing local dependency");
fs.writeFileSync(process.argv[2], html);
