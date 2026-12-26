import { fileURLToPath, URL } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig, type Plugin } from "vite";

/**
 * v4.0.1：构建时在 dist 里写一份 version.json（提交号 + 构建时间）。
 * 已打开的页面定时读它，和自己打包时的版本号一比，就知道服务器上已经是新版本了。
 * 走 nginx 的 SPA 兜底路由，那里统一 no-cache，所以总能读到最新的一份。
 */
function versionFile(): Plugin {
  return {
    name: "kbsite-version-file",
    apply: "build",
    generateBundle() {
      this.emitFile({
        type: "asset",
        fileName: "version.json",
        source: JSON.stringify({
          sha: process.env.VITE_BUILD_SHA || "dev",
          built_at: new Date().toISOString(),
        }),
      });
    },
  };
}

// The dev proxy is what lets the frontend call `/api/v1/...` without a
// CORS preflight: the browser only ever talks to the Vite origin, and Vite
// forwards to the backend container. In production nginx does the same job
// (see deploy/nginx), so application code can always use a relative base URL.
export default defineConfig({
  plugins: [vue(), versionFile()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    watch: {
      // Playwright writes its result/trace directory while tests are running.
      // It must never look like an application source edit to the dev server.
      ignored: ["**/.playwright/**"],
    },
    proxy: {
      "/api": {
        // 127.0.0.1, not localhost: on this Windows host localhost resolves to
        // IPv6 ::1 first, while compose maps the API on IPv4 only.
        // VITE_PROXY_TARGET overrides the target without editing this file —
        // the full stack exposes the API only through nginx on port 80, so a
        // dev server pointed at the full stack uses http://127.0.0.1:80.
        target: process.env.VITE_PROXY_TARGET || "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    target: "es2022",
    // Heavy, rarely-changing dependencies get their own chunks so a normal
    // content edit does not invalidate them in every visitor's cache.
    rollupOptions: {
      output: {
        manualChunks: {
          vue: ["vue", "vue-router", "pinia"],
          ui: ["naive-ui"],
          markdown: ["markdown-it", "dompurify"],
        },
      },
    },
  },
});
