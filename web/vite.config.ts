import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { fileURLToPath, URL } from "node:url";
import { buildInfo } from "./scripts/build-info.mjs";
const identity = buildInfo();
export default defineConfig({
  define: { __MW_BUILD_INFO__: JSON.stringify(identity) },
  plugins: [react(), tailwindcss(), { name: "build-info", generateBundle() { this.emitFile({ type: "asset", fileName: "build-info.json", source: JSON.stringify(identity) }); } }],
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
