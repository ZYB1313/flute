<script setup lang="ts">
/**
 * 「邀请他人」弹窗（v1.5）：头像下拉入口。
 *
 * 醒目展示我的邀请码与绑定邮箱（邀请码绑定当前登录账号），一键复制码/链接，
 * 战绩统计，以及「邀请说明」浮窗（与登录页同一套规则文案）。
 */
import { NButton, NSpin } from "naive-ui";
import { computed, ref, watch } from "vue";

import { getInviteOverview, type InviteOverview } from "@/api/invite";
import { useAuthStore } from "@/stores/auth";

const open = defineModel<boolean>("open", { default: false });

const auth = useAuthStore();
const data = ref<InviteOverview | null>(null);
const loading = ref(false);
const infoOpen = ref(false);
const copied = ref<"code" | "link" | null>(null);

const link = computed(() =>
  data.value ? `${window.location.origin}/login?invite=${data.value.code}` : "",
);

watch(
  open,
  async (v) => {
    if (!v) {
      infoOpen.value = false;
      return;
    }
    if (data.value) return;
    loading.value = true;
    try {
      data.value = await getInviteOverview();
    } catch {
      data.value = null;
    } finally {
      loading.value = false;
    }
  },
  { immediate: true },
);

async function copy(kind: "code" | "link"): Promise<void> {
  const text = kind === "code" ? (data.value?.code ?? "") : link.value;
  try {
    await navigator.clipboard.writeText(text);
    copied.value = kind;
    setTimeout(() => (copied.value = null), 1600);
  } catch {
    // 剪贴板被拒：文本仍在屏上可手动复制。
  }
}
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="inv-overlay" @click.self="open = false">
      <div class="inv-modal" role="dialog" aria-label="邀请他人">
        <header class="inv-head">
          <h3 class="inv-title">邀请他人</h3>
          <button type="button" class="inv-close" aria-label="关闭" @click="open = false">
            ×
          </button>
        </header>

        <NSpin v-if="loading" />
        <template v-else-if="data">
          <!-- 醒目邀请码 -->
          <div class="inv-code-box">
            <span class="inv-code-label">我的邀请码</span>
            <code class="inv-code" data-test="invite-code">{{ data.code }}</code>
            <NButton size="small" secondary @click="copy('code')">
              {{ copied === "code" ? "已复制" : "复制邀请码" }}
            </NButton>
          </div>

          <!-- 绑定邮箱：邀请码归属当前登录账号 -->
          <p class="inv-bound" data-test="invite-bound-email">
            绑定邮箱：<strong>{{ auth.user?.email ?? "" }}</strong>
            （邀请码与该账号绑定，奖励计入此账号）
          </p>

          <div class="inv-stats">
            <span>已邀请 {{ data.invitee_count }} 人</span>
            <span>已转化 {{ data.converted_count }} 人</span>
            <span>已得 {{ data.earned_credits }} Credits</span>
          </div>

          <div class="inv-link-row">
            <span class="inv-link">{{ link }}</span>
            <NButton size="tiny" secondary @click="copy('link')">
              {{ copied === "link" ? "已复制" : "复制链接" }}
            </NButton>
          </div>

          <div class="inv-actions">
            <NButton size="small" type="primary" @click="infoOpen = true">邀请说明</NButton>
          </div>
        </template>
        <p v-else class="inv-error">邀请信息加载失败，请稍后重试。</p>

        <!-- 邀请说明浮窗（二层） -->
        <div v-if="infoOpen" class="inv-info-overlay" @click.self="infoOpen = false">
          <div class="inv-info-modal" role="dialog" aria-label="邀请规则">
            <h4 class="inv-info-title">邀请规则</h4>
            <ul class="inv-info-list">
              <li>好友注册时填你的邀请码，好友得 {{ data?.invitee_credits ?? 2000 }} Credits。</li>
              <li>好友完成首次成功解析后，你再得 {{ data?.inviter_credits_per_invite ?? 2000 }} Credits；空注册不发奖。</li>
              <li>你的累计奖励上限 {{ data?.cap_credits ?? 20000 }} Credits。</li>
              <li>邀请码可反复使用；复制带码链接发给好友，打开自动填入。</li>
              <li>Credits 可用于自建库解析、AI 生图与刷题 AI 出题；阅读 / 测验 / 费曼 / 图谱永久免费。</li>
            </ul>
            <NButton size="small" block secondary @click="infoOpen = false">知道了</NButton>
          </div>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.inv-overlay {
  position: fixed;
  inset: 0;
  z-index: 400;
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  background: rgba(4, 6, 12, 0.55);
  backdrop-filter: blur(6px);
}

.inv-modal {
  position: relative;
  width: min(440px, 100%);
  max-height: 84vh;
  overflow-y: auto;
  padding: var(--sp-5);
  border-radius: 22px;
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  box-shadow: var(--shadow-2);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.inv-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.inv-title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 700;
}

.inv-close {
  border: 0;
  background: none;
  font-size: 20px;
  line-height: 1;
  color: var(--c-text-muted);
  cursor: pointer;
}

.inv-code-box {
  display: flex;
  align-items: center;
  gap: var(--sp-3);
  padding: var(--sp-4);
  border-radius: var(--r-lg);
  background: color-mix(in srgb, var(--c-accent) 10%, transparent);
  border: 1px solid color-mix(in srgb, var(--c-accent) 35%, transparent);
}

.inv-code-label {
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.inv-code {
  flex: 1;
  user-select: all;
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-2xl);
  font-weight: 800;
  letter-spacing: 0.12em;
  color: var(--c-accent);
}

.inv-bound {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.inv-bound strong {
  color: var(--c-text);
}

.inv-stats {
  display: flex;
  flex-wrap: wrap;
  gap: var(--sp-4);
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
}

.inv-link-row {
  display: flex;
  align-items: center;
  gap: var(--sp-2);
}

.inv-link {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  word-break: break-all;
}

.inv-actions {
  display: flex;
  justify-content: flex-end;
}

.inv-error {
  margin: 0;
  color: var(--c-danger);
  font-size: var(--fs-sm);
}

.inv-info-overlay {
  position: absolute;
  inset: 0;
  z-index: 10;
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  border-radius: inherit;
  background: color-mix(in srgb, var(--c-bg) 70%, transparent);
  backdrop-filter: blur(6px);
}

.inv-info-modal {
  width: 100%;
  padding: var(--sp-4);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  border: 1px solid var(--c-border);
  box-shadow: var(--shadow-2);
}

.inv-info-title {
  margin: 0 0 var(--sp-2);
  font-size: var(--fs-base);
  font-weight: 650;
  color: var(--c-accent);
}

.inv-info-list {
  margin: 0 0 var(--sp-3);
  padding-left: 1.1em;
  display: flex;
  flex-direction: column;
  gap: var(--sp-1);
  font-size: var(--fs-sm);
  line-height: 1.7;
  color: var(--c-text-muted);
}
</style>
