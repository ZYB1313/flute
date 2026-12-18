<script setup lang="ts">
/**
 * Admin console shell: fixed sider + header + routed content.
 *
 * Deliberately NOT reusing `ReaderLayout.vue`. The reader layout is built around
 * a document tree, a command palette and the A6 licence gate — none of which
 * mean anything to an operator, and several of which (the licence gate in
 * particular) would actively misfire on an admin token. Two shells, two jobs.
 *
 * The sider menu keys ARE the route names, so highlight and navigation stay in
 * step with the URL without a parallel mapping to keep honest. A deep-linked or
 * back-button navigation updates `route.name`, which the computed `activeKey`
 * reads, so the menu cannot drift from where the operator actually is.
 */
import { NButton, NMenu, useMessage, type MenuOption } from "naive-ui";
import { computed } from "vue";
import { useRoute, useRouter } from "vue-router";

import { useAdminAuthStore } from "@/stores/adminAuth";
import { useUiStore } from "@/stores/ui";

const route = useRoute();
const router = useRouter();
const message = useMessage();
const adminAuth = useAdminAuthStore();
const ui = useUiStore();

const menuOptions: MenuOption[] = [
  // 内容治理排在最前：运营每天先看书与文件，配置类是偶尔才动的。
  { label: "书籍", key: "admin-books" },
  { label: "标签管理", key: "admin-tags" },
  { label: "模型通道", key: "admin-channels" },
  // 大题陪写紧跟模型通道：陪写通道/模型池直接引用通道列表，运营通常一起配。
  { label: "大题陪写", key: "admin-solve" },
  // 自建库紧跟模型通道：两者都是「上游额度与拥堵」，运营通常一起看。
  { label: "自建库", key: "admin-self-build" },
  { label: "激活码批次", key: "admin-codes" },
  // 用户管理紧跟激活码：发码之后紧接着就是「谁兑换了、要不要处置」。
  { label: "用户管理", key: "admin-users" },
  // v1.9 赞助发码对照：用户凭订单号/邮箱自查激活码的数据源。
  { label: "赞助发码", key: "admin-sponsor" },
  // 1.2.1 任务B：用户发给 AI 的内容（站主改约 I20），查看 + 导出 .md。
  { label: "用户 AI 内容", key: "admin-ai-content" },
  { label: "系统状态", key: "admin-system" },
  { label: "审计日志", key: "admin-audit" },
  { label: "站点配置", key: "admin-config" },
  { label: "上传知识库", key: "admin-imports" },
  { label: "支付订单", key: "admin-payments" },
  { label: "账号安全", key: "admin-security" },
  // v1.2.4：爱发电售卖恢复启用口径；订单页横幅按实际配置显示状态并可一键开启。
  { label: "爱发电订单", key: "admin-orders" },
];

/** The highlighted menu item, derived from the live route so it can't drift. */
const activeKey = computed<string>(() => String(route.name ?? ""));

const pageTitle = computed<string>(() =>
  typeof route.meta.title === "string" ? route.meta.title : "管理后台",
);

/** Current theme name for the toggle's tooltip. */
const themeLabel = computed<string>(() => {
  const map: Record<string, string> = { light: "浅色", dark: "深色", system: "跟随系统" };
  return map[ui.themeMode] ?? "主题";
});

function onMenuSelect(key: string): void {
  if (key !== route.name) {
    void router.push({ name: key });
  }
}

async function onSignOut(): Promise<void> {
  await adminAuth.signOut();
  message.success("已退出管理后台");
  await router.replace({ name: "admin-login" });
}

function backToSite(): void {
  // Reader and console are one SPA, so this is an in-app navigation. An operator
  // with no reader session simply lands on the reader login, which is correct:
  // "back to the site" means the site, not the console.
  void router.push({ name: "home" });
}
</script>

<template>
  <div class="admin">
    <aside class="admin__sider">
      <div class="admin__brand">
        <img
          class="admin__brand-mark"
          :src="ui.isDark ? '/flute-icon-dark.png' : '/flute-icon-light.png'"
          alt="Flute"
        />
        <span class="admin__brand-text">Flute 管理后台</span>
      </div>

      <n-menu
        class="admin__menu"
        :value="activeKey"
        :options="menuOptions"
        :indent="18"
        @update:value="onMenuSelect"
      />

      <div class="admin__sider-foot">
        <n-button text size="small" @click="backToSite">← 返回前台</n-button>
      </div>
    </aside>

    <div class="admin__main">
      <header class="admin__header">
        <h1 class="admin__title">{{ pageTitle }}</h1>
        <div class="admin__user">
          <n-button
            size="small"
            tertiary
            :title="`主题：${themeLabel}（点击切换）`"
            @click="ui.cycleTheme()"
          >
            {{ ui.isDark ? "深色" : "浅色" }}
          </n-button>
          <span class="admin__email">{{ adminAuth.admin?.email }}</span>
          <n-button size="small" secondary @click="onSignOut">退出</n-button>
        </div>
      </header>

      <main class="admin__content">
        <router-view />
      </main>
    </div>
  </div>
</template>

<style scoped>
.admin {
  display: flex;
  /* 固定壳高：全局 #app 禁滚，后台必须自己管内滚，否则长页面被裁、无法滚动。 */
  height: 100%;
  background: var(--c-bg);
}

.admin__sider {
  flex: none;
  width: 220px;
  min-height: 0;
  display: flex;
  flex-direction: column;
  /* v1.6 需求11：整栏不滚，滚动交给菜单区（固定头/脚），
     否则 flex:1 的菜单把栏撑到内容高、overflow 永不触发。 */
  overflow: hidden;
  background: var(--c-bg-elev);
  border-right: 1px solid var(--c-border);
}

.admin__brand {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
  padding: var(--sp-4) var(--sp-4);
  border-bottom: 1px solid var(--c-border);
}

.admin__brand-mark {
  flex: none;
  width: 30px;
  height: 30px;
  /* v2.2.1 新 logo：徽章 PNG 自带圆角与底色，不再圆形裁切。 */
  border-radius: 7px;
}

.admin__brand-text {
  font-size: var(--fs-base);
  font-weight: 650;
  color: var(--c-text);
}

.admin__menu {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: var(--sp-3) var(--sp-2);
}

.admin__sider-foot {
  flex: none;
  padding: var(--sp-3) var(--sp-4);
  border-top: 1px solid var(--c-border);
}

.admin__main {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
}

.admin__header {
  flex: none;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-4);
  padding: var(--sp-4) var(--sp-6);
  background: var(--c-bg-elev);
  border-bottom: 1px solid var(--c-border);
}

.admin__title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 650;
  color: var(--c-text);
}

.admin__user {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
}

.admin__email {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.admin__content {
  flex: 1;
  min-height: 0;
  padding: var(--sp-6);
  overflow-y: auto;
}

@media (max-width: 720px) {
  .admin {
    flex-direction: column;
  }
  .admin__sider {
    width: 100%;
    max-height: 45vh;
    border-right: 0;
    border-bottom: 1px solid var(--c-border);
  }
  .admin__menu {
    padding: var(--sp-2);
  }
  .admin__content {
    padding: var(--sp-4);
  }
}
</style>
