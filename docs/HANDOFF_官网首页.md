# HANDOFF 官网首页 — 宣传页接管根路径 + 顶栏「了解更多」

日期：2026-11-30。基线 v1.6（head 0028，**本轮无数据库迁移**）。

## 0. 需求 → 落点对照

| # | 需求 | 落点 |
|---|------|------|
| 1 | 访问 www.flutekb.cn 进入宣传首页 | `frontend/public/home/index.html`（单文件内联 CSS/JS）；边缘 nginx `location = /` 反代到前端容器的 `/home/index.html` |
| 2 | 阅读界面顶栏「了解更多」跳宣传页首页 | `AppHeader.vue` 操作区新增 `<a href="/" data-test="header-more">`（整页跳转，非 router.push） |
| 3 | 手机/平板/桌面三档显示 | 规格断点 900/760/640/560 + 竖屏媒体查询；375/768/1440 实测无横滚 |
| 4 | 性能与加载速度 | 字体（Poppins latin 子集 12 个 woff2）、three r169 核心+3 addons、GLB 全部**同源自托管**；QR 与官方 logo 内联 base64；首屏外内容纯 HTML；滚出首屏暂停 rAF；`prefers-reduced-motion` 停自转 |
| 5 | 美观 | 按《Flute官网首页-开发提示词.md》规格：黑底、玻璃立方体六色散折射单行大字 Flute、拖拽旋转+惯性+待机自转、七张功能卡（含虚线「即将上线」）、对比表右列高亮、页脚 QR+联系方式 |

## 1. 路由迁移（应用首页让出根路径）

- 应用首页 `home` 从 `/` 迁到 **`/app`**（`router/index.ts` 父路由改 `/app`；**子路由全部写绝对路径** `/s/:slug`、`/tags`、`/graph` 等——vue-router 相对子路径会拼到父路径下，写相对会破坏既有深链，本轮 e2e 曾因此整片 404，已修）。
- 新增 `{ path: "/", redirect: { name: "home" } }`：只服务 SPA 内部（dev server、旧缓存壳）；生产根路径由 nginx 精确匹配直接给宣传页，不会进 SPA。
- 登录默认落点 `LoginView.vue redirectTo` 兜底改 `/app`；dev autologin 落点同步。
- **旧书签影响**：生产环境旧书签 `/` 现在看到宣传页（预期行为）；`/tags` 等深链不受影响。

## 2. nginx / 编排

- `deploy/nginx/snippets/kb-site.conf` 新增三条 location（http/https 共用单一来源）：
  - `location = /` → `proxy_pass http://kb_frontend/home/index.html`，no-cache（宣传页随运营调整）；
  - `location ^~ /home/vendor/` → 长缓存 immutable（three 模块，版本固定 r169）；
  - `location ^~ /home/assets/` → 长缓存 immutable（GLB）。
- `frontend/nginx.conf`：`location = /home/index.html` try_files =404（**不设缓存头**，边缘统一发，避免重复 Cache-Control）；`~* \.woff2$` 置于指纹资源正则**之前**补 `font/woff2` MIME（stock mime.types 无 woff2）。
- `docker-compose.low-memory.yml` 的 nginx volumes 与基础栈对齐（补 servers/ 与 conf.d/default.conf 挂载；YAML 列表整体替换，两边必须同步）。
- 既有 `/api`、`/login`、`/s/`、附件 403 等路由**一律未动**。

## 3. 首页资产与再生成

- 源文件：`frontend/public/home/index.template.html`（改文案改它）。
- 产物：`frontend/public/home/index.html`，由 `node frontend/scripts/prepare-home.mjs [Q群base64路径] [flute.jpg路径]` 生成：
  1. 下载 Poppins CSS 并自托管 latin/latin-ext woff2，URL 改相对；
  2. 下载 three r169 到 `public/home/vendor/`（扁平布局；GLTFLoader 的 `../utils/BufferGeometryUtils.js` 引用重写为 `./BufferGeometryUtils.js`）；
  3. 校验/下载 `assets/glass-cube.glb`（glTF magic）；
  4. 官方 logo（flute.jpg）PIL 裁黑边 → `flute-logo.png` 内联导航 + `favicon.png`；
  5. Q群 base64 校验 JPEG magic 后内联。
- 三层模型兜底：同源 GLB → motionsites 备援 → RoundedBoxGeometry；WebGL/模块整体不可用时静态大字兜底（`#hero-fallback`），页面不白屏。
- 文案以《Flute官网首页-开发提示词.md》§6 逐字为准；联系方式除爱发电外纯文本；版权行无 ICP。

## 4. 验证基线（本轮实测）

- typecheck 绿；vitest **466 passed / 3 skipped**（与 v1.6 基线一致）。
- e2e 实测全绿：chromium 桌面 **39/39**、chromium-tablet **10/10**、webkit **9/9**。慢机（软件 WebGL）用
  `frontend/playwright.slow.config.ts`（workers=1 + reducedMotion，Lightfall 只渲一帧）：
  `npx playwright test --config=playwright.slow.config.ts --project=chromium`，
  平板/iOS 加 `PW_TABLET=1`/`PW_WEBKIT=1` 与对应 project。冷启动等待已放宽 30s，门禁语义不变。
- 浏览器实测（BrowserUse）：375/768/1440 三档无横滚；锚点落点 84px 不被吸顶遮挡；吸顶毛玻璃、首屏淡出、拖拽旋转、同源 three+GLB 全链路加载、官方 logo 导航均确认。
- **e2e 曾「假失败」的根因**：慢机 dev server 冷启动按需编译 reader 依赖链 >10s，`waitForURL` 10s 超时；非路由缺陷（诊断确认导航最终成功）。已放宽相关等待。

## 5. 部署步骤（服务器，按既有安全顺序）

本轮**无迁移、无后端代码改动**，只需前端镜像与 nginx：

1. 备份照旧（虽无 schema 变化，仍建议 pg_dump 惯例）；
2. `DOCKER_BUILDKIT=0 HTTP_PROXY= HTTPS_PROXY= http_proxy= https_proxy= NO_PROXY="*" docker compose build frontend`（代理坏时传统 builder 直连，见 v1.6 踩坑）；
3. `docker compose up -d frontend`；
4. `docker restart kbsite-nginx`（snippets 为卷挂载，重启即生效；若 frontend 容器 IP 变化也必须重启 nginx 防 502）；
5. 核验：`curl -sI https://www.flutekb.cn/` 应 200 且 `Cache-Control: no-cache...`；`curl -s https://www.flutekb.cn/ | grep -c 让知识真正被看见` ≥1；`/home/assets/glass-cube.glb` 200；`/login` 仍为 SPA；登录后落 `/app`。

本地全栈验证同法（build frontend → up -d frontend → restart nginx）。

## 6. 遗留 / 注意

- 宣传页模板源站规格中的 Google Fonts / jsdelivr _importmap 已改同源；若将来升 three 版本，重跑 prepare 脚本并同步 vendor 长缓存（文件名不变、内容变 → 需换文件名或改缓存策略，当前 r169 固定）。
- `public/home/index.template.html` 会随 dist 拷贝（无害，nginx 不暴露路由）；如介意可在 vite 配置排除。
- 顶栏「了解更多」在窄屏保留（与主题/字号同级），未做隐藏断点；如挤占可后续按 680px 隐藏。
- 真机 iOS 安全区/长按菜单仍按 docs/真机测试清单.md 物理确认（与本轮无关）。