import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath, URL } from "node:url";
import { buildInfo } from "./scripts/build-info.mjs";
import { readFileSync } from "node:fs";
const identity = buildInfo();
// Expose selected stateless functions from the classic host scripts as ES modules.
// Rollup eliminates the native-widget code. No licensed assets enter this graph.
const chartModules = new Map([
  ["indicator-coordinator", "chartIndicatorReadBatch,chartIndicatorRows"],
  ["composite-display-batches","chartDisplayBatches"],
  ["indicator-picker","indicatorMatches"],
  ["paio-display","paioObjects"],
  ["nr-breakout-display","nrBreakoutObjects"],
  ["price-format","chartPricePrecision"],
]);
export default defineConfig({
  define: { __MW_BUILD_INFO__: JSON.stringify(identity) },
  plugins: [react(), {
    name: "shared-chart-functions",
    resolveId(id) {
      if(id.startsWith("mw-chart:") && chartModules.has(id.slice(9)))return "\0"+id;
    },
    load(id) {
      if (!id.startsWith("\0mw-chart:")) return;
      const name=id.slice(10), path=fileURLToPath(new URL("../advanced-host/"+name+".js",import.meta.url));
      this.addWatchFile(path);
      return readFileSync(path,"utf8")+"\nexport {"+chartModules.get(name)+"};";
    }
  }, tailwindcss(), { name: "build-info", generateBundle() { this.emitFile({ type: "asset", fileName: "build-info.json", source: JSON.stringify(identity) }); } }],
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  publicDir: process.env.MW_DEV_NATIVE_ASSETS || "vendor",
  build: {
    manifest: true,
    rollupOptions: {input: {desktop: "index.html", mobile: "m/index.html"}},
  },
  server: {
    proxy: {
      "/api": process.env.MARKET_WATCH_API_URL || "http://127.0.0.1:8000",
      "/readyz": process.env.MARKET_WATCH_API_URL || "http://127.0.0.1:8000",
      "/mcp": {
        target: process.env.MARKET_WATCH_API_URL || "http://127.0.0.1:8000",
        changeOrigin: false,
      },
    },
  },
});
