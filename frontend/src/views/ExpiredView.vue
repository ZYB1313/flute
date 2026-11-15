<script setup lang="ts">
/**
 * Licence-expired notice (A6).
 *
 * A separate route rather than an error toast, because the state is durable:
 * an expired user can still sign in, and every content request will keep
 * failing with 40301 until the site owner extends the licence. A toast would
 * vanish and leave them staring at an empty reader, which reads as a bug.
 *
 * Deliberately offers no self-service renewal: there is no payment flow in this
 * product (decision Q2), and a "续费" button that goes nowhere would be worse
 * than an honest instruction to contact the site owner.
 */
import { NButton } from "naive-ui";
import { computed } from "vue";
import { useRouter } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import { clearRenderCache } from "@/composables/useMarkdown";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const router = useRouter();

const expireText = computed(() => {
  const raw = auth.user?.license_expire_at;
  if (!raw) return null;
  const date = new Date(raw);
  return Number.isNaN(date.getTime()) ? raw : date.toLocaleString("zh-CN");
});

const description = computed(() => {
  const status = auth.user?.license_status;
  if (status === "revoked") {
    return "你的访问权限已被停用。如有疑问，请联系站长核实。";
  }
  const when = expireText.value ? `到期时间：${expireText.value}。` : "";
  return `你的订阅已到期，${when}登录状态仍然有效，续期后即可继续阅读全部内容。`;
});

async function signOut(): Promise<void> {
  clearRenderCache();
  await auth.signOut();
  void router.push({ name: "login" });
}
</script>

<template>
  <div class="expired">
    <EmptyState variant="expired" :description="description">
      <template #action>
        <n-button secondary @click="signOut">退出登录</n-button>
      </template>
    </EmptyState>
    <p class="expired__note">
      续期由站长在后台完成，本站不提供自助续费入口。请通过站长提供的联系方式申请延长。
    </p>
  </div>
</template>

<style scoped>
.expired {
  min-height: 100%;
  display: grid;
  place-content: center;
  justify-items: center;
  gap: var(--sp-3);
  padding: var(--sp-7) var(--sp-5);
}

.expired__note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  text-align: center;
}
</style>
