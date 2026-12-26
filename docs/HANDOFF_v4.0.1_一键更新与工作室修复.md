# HANDOFF — v4.0.1 一键更新、课程工作室修复与界面优化
完成时间：2026-12-26

上线步骤见 `docs/上线操作单_v4.0.1_一键更新.md`（首次需手工部署并安装执行器，之后在后台点按钮）。

## 1. 本阶段做了什么

### AI 课程工作室：整课生成失败
- **根因**：工作室在 Celery 里走 AI 网关的 SOLVE 模式，套的是在线问答的 A2 超时（首字 6s / 总 60s）；整节课的 JSON 要几分钟才能写完，
  每次都被中途掐断，然后被当成「格式不对」。另外请求没带 `max_tokens`，部分供应商默认约 4k，也会截断。
- **修复**：`build_gateway(policy_factory=…)` 新增可选参数；`pbl_studio_tasks` 给工作室 worker 单独的超时策略（首字 90s / 总 480s），在线问答不变。
  `studio._ask_reply` 对写全文 / 修改 / 修复传 16000 输出上限，被上游拒绝就去掉上限再试一次；`_ask_json` 遇到截断或格式不对时带纠正提示自动重问一次；
  失败消息写明原因（无通道 / 超时 / 截断 / 上游报错），全文失败时保留大纲。`_json` 能容忍内容里夹带的 Markdown 代码块。

### 一键更新（新功能）
- **执行器** `deploy/updater/flute-updater.sh` + `state.py`：以 systemd 服务 `flute-updater` 常驻宿主机，由 `scripts/install_updater.sh` 安装。
  流程：体检 → 获取（只允许向前更新）→ 备份（pg_dump 并验证、附件、配置，保留 5 份）→ 镜像另存为 `:prev` → `git reset --hard origin/main`
  → 逐个构建 → 等后台任务（≤10 分钟）→ 迁移 → `nginx -t` → 只重建程序容器 → 验收（健康 + check_deploy + 逐表行数对账）。
  迁移失败、nginx 检查不过、验收不过都会退回（镜像 `:prev` + 旧提交）；不自动恢复数据库备份。
- **共享目录** `/opt/flute-updater`：`requests/`（网站容器 uid 10001 可写）、`state/` 与 `logs/`（只读挂载）。`deploy/docker-compose.yml` 的 app 服务新增三个挂载。
- **后端** `app/services/site_update.py`、`app/api/v1/admin/updates.py`（`/api/v1/admin/updates`、`/check`、`/cleanup`、`/update`、`/rollback`、`/logs/{id}`）。
  更新 / 退回要二次确认：开了 TOTP 填动态码（`verify_login_code`），否则填密码；确认失败返回 400（不能 401，后台前端会当成登录失效）。
  审计复用 `config_update` 动作，`detail.op` 区分（为此不加迁移）。
- **前端** 后台菜单「系统更新」（`AdminUpdateView.vue`）：执行器状态、版本、检查结果与更新日志、逐步进度条与步骤说明、实时记录、完整日志、
  出错面板（问题 / 网站是否正常 / 重试 · 清理缓存 · 复制错误信息）、历史记录。
- **新版本提示** `NewVersionNotice.vue`：构建时 `vite.config.ts` 写出 `version.json`，打包时版本号来自 `VITE_BUILD_SHA`（compose 的 `BUILD_SHA`）；
  页面发现服务器版本变了就提示，并在下一次切页时整页刷新。旧分块加载失败（`vite:preloadError` / 路由报错）时自动整页刷新一次。
- **升级中页面**：`deploy/nginx/snippets/kb-site.conf` 在 nginx 连不上上游（502/504）时，网页返回自动刷新的「网站正在升级」，
  `/api` 返回 `{"code":50300,"msg":…,"upgrading":true}`（503）。安全头保留。

### 界面优化（首轮）
- `styles/motion.css`：按钮按压、卡片上浮、列表依次进场、后台切页转场、回到顶部按钮；`prefers-reduced-motion` 下全部关闭。
- 后台切页回到顶部；长页面「回到顶部」（`ScrollTopButton.vue`，阅读区跟随页面自己的滚动区）。
- 站点配置：分区目录 + 滚动高亮 + 底部固定保存栏；删除无用的「Git 同步」和「AI 大模型（预留）」，仍在使用的公共 API Key 与联网搜索两项并入「AI 公共设置」
  （后端配置键与已存值不动）。PBL 后台头图收紧；微项目卡片悬浮效果；后台登录回车重复提交修复。

## 2. 验收门禁结果
- 执行器流程测试 `deploy/updater/tests/run.sh`（假 docker、本地裸仓库扮演 GitHub）：30 passed，覆盖检查、更新、已是最新、历史改写、
  非法申请单、构建失败、迁移失败、验收失败自动退回、无上一版本、清理。shellcheck 无警告。
- nginx：`nginx -t` 通过；用自签证书实测网页 / 接口两种「升级中」响应与安全头。
- 后端：`test_site_update_v401.py` 5 passed；`test_pbl_studio_v400.py` 与网关配置相关 51 passed；`test_router_assembly.py` 通过。未跑全量。
- 前端：vue-tsc 零错误；`admin-updates-v401.spec.ts` 8 passed、`scroll-top-v401.spec.ts` 2 passed，相关 spec 均通过；`vite build` 产出 `version.json`。

## 3. 已知偏差与未完成
- 没有在真实服务器上跑过一键更新全流程（本地只有假 docker 流程测试）。首次在服务器上使用时建议开发者在场。
- 切换版本需要停 15–40 秒，不是零停机（2GB 内存不适合新旧两套并存）；服务器升配后可改成蓝绿切换。
- 工作室修复没有用真实模型完整生成过一节课（本地无模型通道）。
- `app/services/ai_service.py` 是早期遗留、无人调用的模块，本次只从后台页面去掉了对应配置，代码未删。
