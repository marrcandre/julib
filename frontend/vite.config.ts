import { defineConfig } from "vitest/config";
import vue from "@vitejs/plugin-vue";
import { readFileSync } from "node:fs";
import { sandboxApiTarget } from "./src/sandbox-mode";
const packageJson = JSON.parse(
  readFileSync(new URL("./package.json", import.meta.url), "utf8"),
);
export default defineConfig({
  plugins: [vue()],
  define: {
    __APP_VERSION__: JSON.stringify(packageJson.version),
    __JULIB_MODE__: JSON.stringify(process.env.JULIB_MODE === "sandbox" ? "sandbox" : "normal"),
  },
  server: {
    host: "127.0.0.1",
    ...(process.env.JULIB_MODE === "sandbox" ? { port: 5174, strictPort: true } : {}),
    proxy: {
      "/api": { target: sandboxApiTarget(process.env), changeOrigin: false },
      "/accounts": { target: sandboxApiTarget(process.env), changeOrigin: false },
      "/admin": { target: sandboxApiTarget(process.env), changeOrigin: false },
      "/static": { target: sandboxApiTarget(process.env), changeOrigin: false },
    },
  },
  test: { environment: "jsdom", include: ["tests/**/*.test.ts"] },
});
