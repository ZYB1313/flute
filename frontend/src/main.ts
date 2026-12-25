/**
 * Application bootstrap.
 *
 * Order matters: Pinia is installed before the router, because the router's
 * `beforeEach` guard calls `useAuthStore()` on the very first navigation and a
 * store used before its Pinia instance exists throws "getActivePinia was called
 * with no active Pinia".
 */

import { createPinia } from "pinia";
import { createApp } from "vue";

import App from "./App.vue";
import { router } from "./router";

// KaTeX 的样式与字体**本地打包**（F6：禁 CDN）。
// 这个包自带 woff2/woff/ttf，Vite 会把它们作为静态资源产出到 dist/assets，
// 因此离线与内网环境下公式照常显示，不依赖任何外部域名。
// 必须放在 base.css 之前：base.css 里的 .katex 覆盖规则要能赢过它。
import "katex/dist/katex.min.css";
import "./styles/base.css";
import "./styles/notes.css";

const app = createApp(App);

app.use(createPinia());
app.use(router);

// A render error in one view should not blank the whole SPA. Vue's built-in
// handler logs it; the ErrorBoundary component handles the recoverable cases.
app.config.errorHandler = (err, _instance, info) => {
  console.error("[kbsite] 未捕获的渲染错误", info, err);
};

app.mount("#app");
