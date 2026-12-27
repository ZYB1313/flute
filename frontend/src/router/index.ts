/**
 * Router and its guards.
 *
 * The guard mirrors the server's gate order rather than inventing its own:
 * signed in first, then licence (A6). Getting that order wrong shows an
 * expired user the login screen, which reads as "your password failed" and
 * sends them down a dead end -- they are signed in, they are simply out of
 * time, and the only action available is contacting the site owner.
 *
 * Client-side guards are a navigation convenience, not a control. Every route
 * here is backed by an endpoint that re-checks the same thing from the token,
 * so a hand-edited URL or a replayed token gets a 401/403 from the API even if
 * the guard were removed entirely (F2).
 */

import { createRouter, createWebHistory, type RouteLocationNormalized } from "vue-router";

import { useAdminAuthStore } from "@/stores/adminAuth";
import { useAuthStore } from "@/stores/auth";

const routes = [
  {
    path: "/login",
    name: "login",
    component: () => import("@/views/LoginView.vue"),
    meta: { public: true, title: "登录" },
  },
  {
    path: "/purchase",
    name: "purchase",
    component: () => import("@/views/PurchaseView.vue"),
    meta: { public: true, title: "赞助" },
  },
  {
    path: "/privacy",
    name: "privacy",
    component: () => import("@/views/LegalView.vue"),
    meta: { public: true, title: "隐私政策" },
  },
  {
    path: "/terms",
    name: "terms",
    component: () => import("@/views/LegalView.vue"),
    meta: { public: true, title: "用户协议" },
  },
  {
    path: "/expired",
    name: "expired",
    component: () => import("@/views/ExpiredView.vue"),
    meta: { title: "订阅已到期" },
  },
  {
    // 官网首页（nginx 根路径接管的静态宣传页）让出了 "/"：应用首页迁到 /app。
    // 子路由保持相对路径，/tags、/s/... 等既有 URL 不变。
    path: "/app",
    component: () => import("@/views/ReaderLayout.vue"),
    children: [
      {
        path: "",
        name: "home",
        component: () => import("@/views/HomeView.vue"),
        meta: { title: "知识库" },
      },
      {
        // 绝对路径：父路由迁 /app 后仍保留 /s/... 既有深链（相对路径会拼成 /app/s/...）。
        path: "/s/:slug",
        name: "space",
        component: () => import("@/views/SpaceView.vue"),
        meta: { title: "知识库" },
        props: true,
      },
      {
        path: "/s/:slug/n/:nodeId",
        name: "doc",
        component: () => import("@/views/DocView.vue"),
        meta: { title: "阅读" },
        props: true,
      },
      {
        path: "/tags",
        name: "tags",
        component: () => import("@/views/TagsView.vue"),
        meta: { title: "标签" },
      },
      {
        // One tag's note list. Uses a static path plus a `?tag=` query rather than
        // `/tags/:tag`, for the same reason the backend endpoint does: tags here are
        // hierarchical (`数学/分析`) and a `:tag` param matches only ONE segment, so a
        // slash would split the tag across segments and match nothing. A query value
        // carries a slash verbatim. No `props: true`: the view reads `route.query.tag`.
        path: "/tags/detail",
        name: "tag-detail",
        component: () => import("@/views/TagDetailView.vue"),
        meta: { title: "标签笔记" },
      },
      {
        // The cross-library collection. Distinct from the sidebar's starred
        // section, which only covers the currently open library.
        path: "/starred",
        name: "starred",
        component: () => import("@/views/StarredView.vue"),
        meta: { title: "收藏夹" },
      },
      {
        path: "/graph",
        name: "graph",
        component: () => import("@/views/GraphView.vue"),
        meta: { title: "知识图谱" },
      },
      {
        // 「我的学习」（C8）。看板每次进入实时聚合，不读任何生成好的文件；
        // 导出与一键清空也在这个页面，用户不必去后台找自己的数据。
        path: "/learning",
        name: "learning",
        component: () => import("@/views/LearningView.vue"),
        meta: { title: "我的学习" },
      },
      {
        // V3.6.0 我的笔记：编辑器。阅读、问答、命题仍走 /s/notes-…/n/…。
        path: "/app/notes/:noteId?",
        name: "notes",
        component: () => import("@/views/NotesView.vue"),
        meta: { title: "我的笔记" },
        props: true,
      },
      {
        // v2.4.0：账号内的 AI 交互图解。列表与详情都在服务端按 user_id 收窄。
        path: "/app/charts",
        name: "charts",
        component: () => import("@/views/MyChartsView.vue"),
        meta: { title: "我的图表" },
      },
      {
        path: "/app/charts/:id",
        name: "chart-detail",
        component: () => import("@/views/ChartDetailView.vue"),
        meta: { title: "互动图解" },
        props: true,
      },
      {
        // 订阅（v1.4）：Credits 余额、页数与 Credits 对照表、加量包。
        // 入口有两处：自建库页与用户头像下拉菜单。
        path: "/subscription",
        name: "subscription",
        component: () => import("@/views/SubscriptionView.vue"),
        meta: { title: "订阅" },
      },
      {
        // 自建库（v1.3）：上传 PDF → 平台解析 → 生成仅自己可见的知识库。
        // 不加 meta.public，自动受登录 + 许可证守卫；任务与额度再由后端按
        // user_id 过滤，别人的任务一律 404。
        path: "/self-build",
        name: "self-build",
        component: () => import("@/views/SelfBuildView.vue"),
        meta: { title: "自建库" },
      },
      {
        // 自建库试用锁落地页（v1.9）：试用态点自建库进入这里，展示效果示意
        // 与购买解锁按钮。真正的锁在后端（自建库接口对 trial 态 403）。
        path: "/self-build-locked",
        name: "self-build-locked",
        component: () => import("@/views/SelfBuildLockedView.vue"),
        meta: { title: "自建库 · 激活后可用" },
      },
      {
        // 画线栏（I4）。不加 meta.public，因此自动受登录 + 许可证守卫保护；
        // 数据本身再由后端按 user_id 过滤（I6），两道闸各自独立。
        path: "/highlights",
        name: "highlights",
        component: () => import("@/views/HighlightsView.vue"),
        meta: { title: "我的画线" },
      },
      {
        // V2.0.0 大题刷题（V-A1）。绝对路径子路由（V-F4）：父路由在 /app，
        // 深链 /app/solve 不随父路径拼接漂移。登录 + 许可证守卫自动覆盖；
        // solve_enabled 总开关由后端端点把关，前端只做表现层降级。
        path: "/app/solve",
        name: "solve",
        component: () => import("@/views/SolveView.vue"),
        meta: { title: "大题刷题" },
      },
      {
        // V2.0.0 改错题（V-A1 三台阶）。与刷题页同口径的绝对路径子路由。
        path: "/app/correct",
        name: "correct",
        component: () => import("@/views/CorrectView.vue"),
        meta: { title: "改错题" },
      },
      {
        // V2.3.0「做」：微项目问题库。登录＋许可证守卫自动覆盖；pbl_enabled
        // 总开关由后端端点把关。
        path: "/app/project",
        name: "project",
        component: () => import("@/views/PblLibraryView.vue"),
        meta: { title: "项目" },
      },
      {
        path: "/app/project/m/:code",
        name: "pbl-micro",
        component: () => import("@/views/PblMicroView.vue"),
        meta: { title: "微项目" },
        props: true,
      },
      {
        path: "/app/project/path/:code",
        name: "pbl-path",
        component: () => import("@/views/PblPathView.vue"),
        meta: { title: "学习路径" },
        props: true,
      },
      {
        // 复习提醒邮件里的链接指到这里，改路径要同步 tasks/pbl_tasks.py。
        path: "/app/project/review",
        name: "pbl-review",
        component: () => import("@/views/PblReviewView.vue"),
        meta: { title: "复习" },
      },
      {
        // 学生自己的课题。激活专属：试用态显示锁页，后端 /projects 同步 403。
        path: "/app/project/workbench",
        name: "project-workbench",
        component: () => import("@/views/ProjectWorkbenchView.vue"),
        meta: { title: "我的项目本" },
      },
    ],
  },
  {
    path: "/admin/login",
    name: "admin-login",
    component: () => import("@/views/admin/AdminLogin.vue"),
    // Public in the sense that no session is required to REACH it — but it is
    // gated by the admin branch below, not the reader branch, so it must not
    // carry `public: true` (that flag is read only by the reader guard).
    meta: { admin: true, adminPublic: true, title: "管理后台登录" },
  },
  {
    path: "/admin",
    component: () => import("@/views/admin/AdminLayout.vue"),
    meta: { admin: true },
    children: [
      {
        path: "",
        // Bare `/admin` redirects to config rather than rendering an empty
        // shell, so the default landing is a real page.
        redirect: { name: "admin-config" },
      },
      {
        path: "config",
        name: "admin-config",
        component: () => import("@/views/admin/AdminConfigView.vue"),
        meta: { admin: true, title: "站点配置" },
      },
      {
        path: "payments",
        name: "admin-payments",
        component: () => import("@/views/admin/AdminPaymentsView.vue"),
        meta: { admin: true, title: "支付订单" },
      },
      {
        path: "orders",
        name: "admin-orders",
        component: () => import("@/views/admin/AdminOrdersView.vue"),
        meta: { admin: true, title: "爱发电订单" },
      },
      {
        path: "imports",
        name: "admin-imports",
        component: () => import("@/views/admin/AdminImportView.vue"),
        meta: { admin: true, title: "上传知识库" },
      },
      {
        path: "security",
        name: "admin-security",
        component: () => import("@/views/admin/AdminSecurityView.vue"),
        meta: { admin: true, title: "账号安全" },
      },
      // I7–I19 的六个新页面。全部带 meta.admin，因此自动走上面那条
      // 「role 必须是 admin」的守卫分支 —— 守卫是路由级的，不是每页自己判。
      {
        path: "books",
        name: "admin-books",
        component: () => import("@/views/admin/AdminBooksView.vue"),
        meta: { admin: true, title: "书籍" },
      },
      {
        path: "books/:spaceId",
        name: "admin-book-detail",
        component: () => import("@/views/admin/AdminBookDetailView.vue"),
        props: true,
        meta: { admin: true, title: "书籍详情" },
      },
      {
        path: "tags",
        name: "admin-tags",
        component: () => import("@/views/admin/AdminTagsView.vue"),
        meta: { admin: true, title: "标签管理" },
      },
      {
        path: "channels",
        name: "admin-channels",
        component: () => import("@/views/admin/AdminChannelsView.vue"),
        meta: { admin: true, title: "模型通道" },
      },
      {
        // 大题陪写：陪写 AI 通道/模型池/超时/反馈/提示词 + APK 镜像。
        path: "solve",
        name: "admin-solve",
        component: () => import("@/views/admin/AdminSolveView.vue"),
        meta: { admin: true, title: "大题陪写" },
      },
      {
        path: "welfare",
        name: "admin-welfare",
        component: () => import("@/views/admin/AdminWelfareView.vue"),
        meta: { admin: true, title: "发福利" },
      },
      {
        // 自建库控制台（v1.3）：MinerU 令牌与拥堵、解析任务、用户额度、用量估算。
        path: "self-build",
        name: "admin-self-build",
        component: () => import("@/views/admin/AdminSelfBuildView.vue"),
        meta: { admin: true, title: "自建库" },
      },
      {
        path: "codes",
        name: "admin-codes",
        component: () => import("@/views/admin/AdminCodesView.vue"),
        meta: { admin: true, title: "激活码批次" },
      },
      {
        path: "system",
        name: "admin-system",
        component: () => import("@/views/admin/AdminSystemView.vue"),
        meta: { admin: true, title: "系统状态" },
      },
      {
        // v4.0.1 一键更新：从 GitHub 拉取最新代码并上线。
        path: "updates",
        name: "admin-updates",
        component: () => import("@/views/admin/AdminUpdateView.vue"),
        meta: { admin: true, title: "系统更新" },
      },
      {
        path: "audit",
        name: "admin-audit",
        component: () => import("@/views/admin/AdminAuditView.vue"),
        meta: { admin: true, title: "审计日志" },
      },
      {
        // 后端 admin/users.py 一直存在，但此前没有页面 —— 指南 §3.3 写的
        // 「后台 → 用户管理 → 强制登出」在界面上点不到。补的是入口，不是能力。
        path: "users",
        name: "admin-users",
        component: () => import("@/views/admin/AdminUsersView.vue"),
        meta: { admin: true, title: "用户管理" },
      },
      {
        // v1.9 赞助发码对照（D6）：增删查、CSV 批量导入、发放状态一览。
        path: "sponsor",
        name: "admin-sponsor",
        component: () => import("@/views/admin/AdminSponsorView.vue"),
        meta: { admin: true, title: "赞助发码" },
      },
      {
        // 1.2.1 任务B：用户发给 AI 的内容（站主改约 I20），查看 + 导出 .md。
        path: "ai-content",
        name: "admin-ai-content",
        component: () => import("@/views/admin/AdminAiContentView.vue"),
        meta: { admin: true, title: "用户 AI 内容" },
      },
      {
        // V2.3.0：PBL 内容运营工作台。所有端点挂 /admin/pbl，鉴权由管理员分支统一把关。
        path: "pbl",
        name: "admin-pbl",
        component: () => import("@/views/admin/AdminPblView.vue"),
        meta: { admin: true, title: "PBL 与内容源" },
      },
    ],
  },
  {
    // 旧书签/历史链接的 "/" 兼容：生产环境根路径由 nginx 直接服务宣传页，
    // 这条重定向只在 SPA 内部（dev server、旧缓存壳）生效。
    path: "/",
    redirect: { name: "home" },
  },
  {
    path: "/:pathMatch(.*)*",
    name: "not-found",
    component: () => import("@/views/NotFoundView.vue"),
    meta: { public: true, title: "页面不存在" },
  },
];

export const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior: (_to, _from, saved) => saved ?? { top: 0 },
});

const APP_TITLE = import.meta.env.VITE_APP_TITLE || "Flute";

router.beforeEach(async (to: RouteLocationNormalized) => {
  // ---------------------------------------------------------------------
  // Admin branch — handled FIRST and returns early.
  //
  // The console and the reader are two front-ends sharing one SPA, with two
  // non-interchangeable token audiences. An admin route must never fall through
  // to the reader guard below: that guard would bounce an operator to the
  // *reader* login page (`{name:"login"}`) and, worse, run the reader's licence
  // gate on an admin token that has no licence — sending them to `/expired`.
  // Keeping this branch self-contained is what makes the two sessions
  // independent end to end.
  // ---------------------------------------------------------------------
  if (to.meta.admin === true) {
    const adminAuth = useAdminAuthStore();

    // Confirm a stored console session before deciding, exactly like the reader
    // branch boots its own store. `adminAuth.boot()` validates against
    // `/auth/admin/me` and clears the tokens if the session is dead server-side.
    if (adminAuth.booting) {
      await adminAuth.boot();
    }

    // The console login page itself is reachable signed-out; a signed-in
    // OPERATOR landing on it is trying to get back into the console. A signed-in
    // non-admin is sent here too, so they see the login screen rather than an
    // unusable console shell.
    if (to.meta.adminPublic === true) {
      if (adminAuth.isConsoleAdmin) {
        return { name: "admin-config" };
      }
      return true;
    }

    // I8: the guard checks the ROLE, not merely "is there a session". A stored
    // projection can carry role=user -- hand-edited localStorage, or a reader
    // projection written into the console's key by a bug -- and `isSignedIn`
    // would wave it through. Every API call inside the console would then 403
    // (the server's AdminRoleGuardMiddleware, I7), leaving a shell that renders
    // and errors on every action. Bouncing here turns that into one redirect.
    //
    // This is a navigation convenience, NOT the control: the server middleware is
    // the control, and it rejects the same token with 403 regardless of what the
    // front end decided. The two layers are deliberately kept in agreement about
    // what "signed in to the console" means.
    if (!adminAuth.isConsoleAdmin) {
      return { name: "admin-login", query: { redirect: to.fullPath } };
    }

    return true;
  }

  const auth = useAuthStore();

  // Restore a stored session before deciding anything, otherwise the first
  // navigation after a reload would bounce a signed-in user to /login.
  if (auth.booting) {
    await auth.boot();
  }

  // Dev-only auto login: `?autologin=<email>` signs in without rendering the
  // login page at all, so browser automation never sees a login form to trip
  // over. The `import.meta.env.DEV` check sits HERE, on the branch condition,
  // rather than only inside `devAutoLogin`: Vite substitutes the literal
  // `false` at build time, so esbuild folds the entire block away and neither
  // the `autologin` query name nor the login call reaches a production bundle.
  // Gating only inside the callee would leave this branch reachable dead code.
  if (!auth.isSignedIn && import.meta.env.DEV) {
    const raw = to.query.autologin;
    const autoEmail = typeof raw === "string" && raw.includes("@") ? raw : null;
    if (autoEmail && (await auth.devAutoLogin(autoEmail))) {
      // Redirect to wherever they were heading, minus the autologin param so a
      // later reload does not attempt to log in again.
      const query = { ...to.query };
      delete query.autologin;
      return { path: to.path === "/login" ? "/app" : to.path, query };
    }
  }

  if (to.meta.public === true) {
    // A signed-in user hitting /login is trying to get back to content.
    if (to.name === "login" && auth.isSignedIn) {
      return auth.canReadContent ? { name: "home" } : { name: "expired" };
    }
    return true;
  }

  if (!auth.isSignedIn) {
    return { name: "login", query: { redirect: to.fullPath } };
  }

  // Gate order matters: check the licence AFTER identity, so an expired user
  // sees the expiry notice instead of being told to log in again (A6).
  if (!auth.canReadContent) {
    return to.name === "expired" ? true : { name: "expired" };
  }

  return true;
});

router.afterEach((to) => {
  const pageTitle = typeof to.meta.title === "string" ? to.meta.title : "";
  document.title = pageTitle ? `${pageTitle} · ${APP_TITLE}` : APP_TITLE;
});
