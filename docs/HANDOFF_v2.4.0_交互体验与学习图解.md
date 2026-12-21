# HANDOFF — v2.4.0 交互体验、订单取消与 AI 学习图解

完成时间：2026-12-20

## 1. 本阶段做了什么

- **AI 学习图解**：新增 `ai_charts` 表、`ai_chart_service`、`/api/v1/ai/charts*` 4 个端点；五类受约束交互图解（概念关系、对比表、分步流程、参数/函数、几何探索），答案旁「生图演示」入口，SSE 生成进度，站内常驻气泡通知，「学习 → 我的图表」列表与交互详情页。仅保存白名单语义 JSON，前端可信 Vue 组件绘制；函数采样在服务端完成，模型输出不能夹带 HTML/CSS/JS。生成的图与原 AI 文字回答绑定、按 `user_id` 隔离，查看不重复扣费。
- **计费**：通用 `credit_service` 增加 `ai_chart` 特征，默认每次 **70 Credits**，失败或连接中断自动全退；`ai_chart` 独立成本参数与毛利护栏，配置价低于保本线时暂停新生成。价格/成本/次数均可通过 site_config 覆盖，不新增常驻进程。
- **待支付 Credits 订单取消**：新增 `payment_cancel_usages` 表（每人每北京时间自然周默认 3 次，成功取消才计数，周一 00:00 恢复）与 `cancel-preview` / `cancel` 端点；订阅页列出近期订单，二次确认展示实时剩余次数、重置时间与“已转账勿取消”的风险说明；结算层补上 `cancelled` 订单不可再发 Credits 的守卫。首期只允许**本人待支付的扫码加量包**取消，爱发电订单明确不支持自助取消。
- **顶栏与搜索**：学习组三套按钮共用一个网格轨道，不再改变导航宽度/裁切交叉淡化；移除页面转场 `out-in` 真空段；搜索从顶栏原位置平滑展开到页面上中部（最大 680px 宽、约 58vh 高，不占满屏），无全屏遮罩，显示搜索历史、猜你想找、相关结果；请求序号防止旧响应覆盖新查询，Esc 用捕获阶段关闭。
- **计算器**：普通/科学模式进行宽度与科学键区展开动画；科学模式并排键区、面板加宽到 680px，横竖屏完整显示且内部无纵向滚动；电脑端支持数字和四则运算符、括号、幂、百分号、等号/Enter、Backspace 及小键盘；避开输入控件、模态、IME、修饰键与重复键，`/` 输入除号不再打开搜索。
- **PBL / 项目本 / 自建库**：按幕居中列宽并修复第三幕右侧空白；第三幕宽容器改为当前步骤主列 + 其余步骤次列，窄屏自动单列；工具条底色/毛玻璃只包按钮群；ThreadCanvas 改为紧凑蛇形折返网格 + SVG 连线，全文不截断、备选池也紧凑；项目库顶部新增醒目「打开我的项目本」入口，项目本切换改为圆角矩形管理弹窗，可打开/二次确认删除已有项目；用户端移除 MinerU/视觉回退等内部解析文案，管理后台保留。
- **第 12 项（自己的项目/我的项目本）**：本轮只做现有已授权入口和项目管理 UI，不改数据模型、卡点流程或本地保存；解释与改进提案见交付说明，待站主审阅后再实施。
- **文档/版本**：前端版本 2.4.0；无新 npm/Python 依赖，无新队列/worker。迁移 head `0052_ai_charts_cancel_quota`。
- **测试隔离修复**：`tests/conftest.py` 每个用例结束丢弃进程级 asyncpg 池连接，避免 Windows 上跨 event loop 复用连接导致全量后半段偶发 `NoneType.send`；不改任何断言。

## 2. 验收门禁结果

- 后端新增定向：`test_ai_charts_v240.py` + `test_payment_cancel_v240.py` → **17 passed**；既有支付/额度定向 → **44 passed**（shop_topup/manual_pay/credits/migration parity）。
- 前端类型检查：`npx vue-tsc --noEmit -p tsconfig.app.json` → **PASS**；生产构建 `npm run build` → **PASS**（仅既有动态导入/大 chunk 提示）。
- 真实 Chromium：现有平板 `tablet-fixes` 的导航/计算器/PBL 悬浮面板 **8 passed**（768/820 竖屏、1024/1080 横屏）；新增 `e2e/v240.spec.ts` 覆盖搜索形变、订单取消二次确认、我的图表/详情交互 → **3 passed**。临时 Chromium 探针覆盖五类图解的 420px 问答栏、宽详情、缩略图、深浅色、键盘与 reduced-motion。
- 迁移实测：空库 `alembic upgrade head` → 0052 成功，58 张 public 表（57 ORM + alembic_version）。
- 全量测试：前端最终重跑 **1262 passed / 3 skipped**（88 passed / 3 skipped spec，耗时 200.33s）；后端 **2047 passed / 3 warnings**（耗时 1154.79s，wrapper 退出码 0）。后端前两次全量各为 2046 passed / 1 failed（同一个 `test_router_assembly` 用例跨 event loop 复用 asyncpg 连接；单测与整文件复跑均 63 passed），修复 conftest 隔离后重跑全量通过。

## 3. 已知偏差与未完成

- **AI 图解真实上游未联调**：计费/SSE/校验/重试/退款与前端均用脚本化网关验证；真实 GLM/DeepSeek 的 JSON 稳定性、图解正确率、首字与总耗时仍需在预发用真实问题抽测。未通过校验会自动退费，不会把错误结构交给前端。
- **图价保本是配置测算，不是上游报价承诺**：默认按输入 ¥2/百万 token、输出 ¥8/百万 token、单次输入≤7000、输出≤1600、最多 2 次尝试、45% 目标毛利、最低目录单价折算；运营须按实际通道单价在 site_config 校准。配置价低于保本线时接口会暂停，不会亏本硬卖。
- **生图进行中依赖当前站内会话**：SSE 请求由 `charts` store 持有，站内切页仍会继续并弹完成通知；刷新/关闭页面或断开连接会中止生成并退回 Credits（另有 5 分钟巡查兜底），没有做离线后台生成任务。
- **取消订单仅扫码渠道**：爱发电无按订单取消 API，晚到付款回退 `intake_order` 有误发激活码风险，故首期禁止自助取消并在 UI 明说；取消不会使站内静态收款码失效，已转账者须联系站长，确认弹窗已明确提醒。
- **ThreadCanvas 极端文案允许滚动兜底**：现网常规 4–5 张卡 + 1–2 张干扰卡目标是单屏，schema 上限的超长/超多卡在保留全文和可读字号前提下不承诺单屏；真实浏览器长内容视觉验收仍应补一次。
- **搜索历史为本地存储**：无跨设备同步；猜你想找复用现有全文检索前 4 条，没有新推荐服务。
- 第 12 项“自己的项目”的功能重构**故意未做**，等待站主审阅改进提案。

## 4. 环境事实

- 数据库 57 张 ORM 表；迁移 52 个，head `0052_ai_charts_cancel_quota`；API 路由装饰器 268 个；后端测试文件 154；前端 spec 91；Pinia store 13。
- 新增配置键：`ai_chart_price_credits`、`ai_chart_input_cost_per_m`、`ai_chart_output_cost_per_m`、`ai_chart_target_margin`、`ai_chart_max_input_tokens`、`ai_chart_max_output_tokens`、`ai_chart_max_attempts`、`payment_cancel_weekly_limit`。
- 新增端点：GET `/api/v1/ai/charts/meta`、GET `/api/v1/ai/charts`、GET `/api/v1/ai/charts/{chart_id}`、POST `/api/v1/ai/charts`（SSE）；GET `/api/v1/shop/orders/{out_trade_no}/cancel-preview`、POST `/api/v1/shop/orders/{out_trade_no}/cancel`。
- Windows 宿主机后端全量仍须预导入 pymupdf 并用 `backups-local/run_pytest_v240.py` 显式退出；此为本机原生退出问题，不改断言。

## 5. 下一阶段开工前必读

- 先读：`backend/app/services/ai_chart_service.py`、`backend/app/api/v1/ai_charts.py`、`frontend/src/components/ai/charts/AiChartRenderer.vue`、`frontend/src/stores/charts.ts`、`frontend/src/views/MyChartsView.vue`、`frontend/src/components/search/CommandPalette.vue`。
- 下一步优先级：① 预发真实模型小样本验证图解（结构通过率/事实正确率/耗时）；② 按真实通道单价校准 `ai_chart_*` 成本参数；③ 根据反馈扩充图解交互与移动端细节；④ 用真实浏览器复验 ThreadCanvas 长文本、第 12 项提案待拍板。

## 6. 内存与磁盘影响

新增 2 张低行数用户态表（仅索引查询），无新常驻进程/队列；AI 图解按需加载前端 chunk（AiChartRenderer 约 34KB，gzip 约 12KB），后端仅在用户主动生成时增加一次受 cap 约束的模型调用。
