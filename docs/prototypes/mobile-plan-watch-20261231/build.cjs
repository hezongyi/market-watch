// Build an offline review file from separately sanitized captures.
const fs = require("node:fs"),
  path = require("node:path");
const read = (file) => fs.readFileSync(file, "utf8");
const data = process.argv[2] || "/inputs";
const asset = (name) => path.join(data, name);
const screens = ["list", "d0", "d1", "d2", "d3", "d4", "b3"];
const capture = Object.fromEntries(
  screens.map((key) => [key, "data:image/png;base64," + fs.readFileSync(asset(key + ".png")).toString("base64")]),
);
const root = path.resolve(require.resolve("react/package.json"), "../..");
const bundle = require("esbuild").buildSync({
  entryPoints: ["preview.jsx"],
  bundle: true,
  write: false,
  minify: true,
  jsx: "automatic",
  target: "es2021",
  nodePaths: [root],
  define: {
    "process.env.NODE_ENV": '"production"',
    SNAPSHOT: JSON.stringify({
      capture,
      times: JSON.parse(read(asset("times.json"))),
      plans: JSON.parse(read(asset("plans.json"))),
      bars: JSON.parse(read(asset("chart.json"))),
    }),
  },
}).outputFiles[0].text;
const license = ["lucide-react", "react", "react-dom"]
  .map((lib) => read(path.join(root, lib, "LICENSE")))
  .join("\n");
fs.writeFileSync(
  process.argv[3] || "/out/index.html",
  `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,nofollow">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'">
<title>Market Watch · 计划值守预览</title><link rel="icon" href="data:,">
<style>${read("preview.css")}</style><body><div id="root"></div><script>${bundle.replace(/<\/script/gi, "<\\/script")}</script><!--${license}--></body></html>`,
);
