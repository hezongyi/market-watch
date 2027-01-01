import { build } from "vite";
import { resolve } from "node:path";
await build({
  root: resolve("tests/oms-preview"),
  configFile: resolve("vite.config.ts"),
  publicDir: false,
  base: "./",
  build: {
    outDir: resolve("../artifacts/v215/preview"),
    emptyOutDir: true,
    rollupOptions: {
      output: { inlineDynamicImports: true },
      input: resolve("tests/oms-preview/index.html"),
    },
  },
});
// Keep the offline copy independent of the app, the network and any login.
import { readFileSync, writeFileSync } from "node:fs";
import { createHash } from "node:crypto";
const dir = "../artifacts/v215/preview/";
const read = (file) => readFileSync(dir + file, "utf8");
const page = read("index.html");
const code = read(page.match(/src="\.\/(.*?)"/)[1]).replaceAll(
  "</script",
  "<\\/script",
);
const hash = createHash("sha256").update(code).digest("base64");
const css = read(page.match(/href="\.\/(.*?)"/)[1]);
writeFileSync(
  dir + "../OMS-R4.html",
  page
    .replace(/<script .*?<\/script>/, "")
    .replace(/<link .*?>/, () => "<style>" + css + "</style>")
    .replace("script-src 'self'", "script-src 'sha256-" + hash + "'")
    .replace(
      "</body>",
      () => '<script type="module">' + code + "</script></body>",
    ),
);
