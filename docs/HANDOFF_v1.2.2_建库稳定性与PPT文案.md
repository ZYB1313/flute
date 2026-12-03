# HANDOFF v1.2.2 · 建库稳定性修复 + 首页 PPT 文案（2026-12-03）

> 线上反复出现「（失败阶段：上传）平台内部处理异常，未能完成本次解析（不是解析服务故障）」，
> PDF/PPT 建库极不稳定。本轮修根因 + 首页自建库入口文案补 PPT。**无迁移、无新增依赖。**

## 1. 根因

1. **瞬断无重试**：预签名 PUT / 轮询 GET / 结果下载跨公网，偶发 TCP reset。
   旧代码一次传输失败 = 整单失败，用户只能手动重试 → 「反复报错」。
2. **异常归类漏洞**：`explain_error` 只认 `httpx.HTTPError`；对象存储返回非法
   redirect Location 等情形抛的是别的异常类型，穿透捕获 → 顶层兜底记成
   `internal_error`（即截图那句「平台内部处理异常」），且该路径不重试。
3. **环境代理干扰**：任务 HTTP 客户端默认 `trust_env=True`，宿主机若设
   `HTTP(S)_PROXY`，MinerU/对象存储流量被代理转发，长 PUT 间歇被 reset。

## 2. 修复

- `mineru_client.py`：
  - `request_upload_urls` / `upload_bytes` / `download_zip` 增加瞬断重试
    （`_TRANSIENT_ATTEMPTS=3`，退避 2s/4s；仅网络/超时/408/429/5xx 重试，
    凭据/坏文件/额度类不重试）。
  - `poll_batch` 对任意传输异常与 5xx 容忍续等（轮询抖动不再判死整片）。
  - `explain_error` 兜底改为「任何异常 → network（可重试）」，杜绝穿透成 internal_error。
- `self_build_tasks.py`：
  - 分片处理抽为 `_attempt_part`，外层对瞬断类错误**换令牌整片重试一次**
    （计费仍只在整片成功后发生，重试不重扣）。
  - HTTP 客户端 `trust_env=False`。
- 前端文案：`HomeView.vue` 入口 aria-label 与卡片描述改「上传 PDF / PPT，自动解析成我的专属知识库」；
  `PurchaseFlow.vue`、`SubscriptionView.vue` 同步「PDF / PPT 自动建库」。

## 3. 测试

- 新增 `backend/tests/test_self_build_retry_v122.py`（9 条）：瞬断重试成功、
  重试预算耗尽、403/401 不重试、非 httpx 异常归类 network、trust_env=False。
- 回归：retry+pipeline+resilience+export+multi+pptx 共 **82 passed**；ruff 全绿。
- 前端：self-build + home-defensive **42 passed**，typecheck / build 绿。

## 4. 部署

按 `docs/Flute项目部署手册_v5.md` 走完整流程（**必须重建 worker-selfbuild 镜像**，
后端代码不挂载；第 8 步 build 已含 worker-selfbuild）。无迁移步骤可跳过第 9 步
（head 仍 0033），但照跑也无害。

## 5. 改动文件

- backend/app/services/mineru_client.py
- backend/app/tasks/self_build_tasks.py
- backend/tests/test_self_build_retry_v122.py（新增）
- frontend/src/views/HomeView.vue
- frontend/src/components/auth/PurchaseFlow.vue
- frontend/src/views/SubscriptionView.vue
- docs/HANDOFF_v1.2.2_建库稳定性与PPT文案.md（本文）
