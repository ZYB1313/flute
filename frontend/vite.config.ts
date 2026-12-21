import { fileURLToPath, URL } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

// The dev proxy is what lets the frontend call `/api/v1/...` without a
// CORS preflight: the browser only ever talks to the Vite origin, and Vite
// forwards to the backend container. In production nginx does the same job
// (see deploy/nginx), so application code can always use a relative base URL.
export default defineConfig({
  plugins: [vue()],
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
