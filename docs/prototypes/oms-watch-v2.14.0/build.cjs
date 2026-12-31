// Offline prototype with synthetic data only.
const fs = require("node:fs"),
  path = require("node:path");
const read = (file) => fs.readFileSync(file, "utf8");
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
  },
}).outputFiles[0].text;
const license = ["lucide-react", "react", "react-dom"]
  .map((lib) => read(path.join(root, lib, "LICENSE")))
  .join("\n");
fs.writeFileSync(
  process.argv[2] || "/out/index.html",
  `<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="no-referrer"><meta name="robots" content="noindex,nofollow">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; connect-src 'none'; form-action 'none'; base-uri 'none'">
<title>个人盯盘助手 · MW-v2.14.0-OMS-WATCH · R2</title><link rel="icon" href="data:,">
<style>${read("preview.css")}</style><body><div id="root"></div><script>${bundle.replace(/<\/script/gi, "<\\/script")}</script><!--${license}--></body></html>`,
);
