<script setup lang="ts">
/**
 * 项目本入口（v3.4.0）：激活专属。试用态显示锁页，其余账号进入工作台。
 * 这里只是表现层，真正的锁在后端（/projects 全部接口对试用态 403）。
 */
import { NButton } from "naive-ui";
import { ref } from "vue";
import { useRouter } from "vue-router";

import PurchaseFlow from "@/components/auth/PurchaseFlow.vue";
import CodeLookupCard from "@/components/common/CodeLookupCard.vue";
import { useAccessStore } from "@/stores/access";
import { useAuthStore } from "@/stores/auth";
import ProjectView from "@/views/ProjectView.vue";

const router = useRouter();
const auth = useAuthStore();
const access = useAccessStore();
const purchaseOpen = ref(false);

async function onCodeAcquired(code: string): Promise<void> {
  if (await auth.redeemCode(code)) access.onActivated();
}
</script>

<template>
  <div v-if="access.isTrial" class="pwl" data-test="project-locked">
    <div class="pwl__card">
      <h2 class="pwl__title">项目本 · 激活后可用</h2>
      <p class="pwl__desc">
        把自己的课题拆成卡点，边做边记，AI 教练陪你一步步推进。之前保存过的项目不会丢，激活后可以继续。
      </p>
      <n-button type="primary" size="large" block data-test="project-buy" @click="purchaseOpen = true">
        购买激活码解锁
      </n-button>
      <n-button secondary size="large" block @click="router.push({ name: 'project' })">
        先去做微项目
      </n-button>
      <CodeLookupCard class="code-lookup" />
    </div>
    <PurchaseFlow
      v-model:open="purchaseOpen"
      :email="auth.user?.email ?? ''"
      force-afdian
      @acquired="onCodeAcquired"
      @activated="access.onActivated()"
    />
  </div>
  <ProjectView v-else />
</template>

<style scoped>
.pwl {
  display: grid;
  min-height: 100%;
  padding: var(--sp-6) var(--sp-4);
  overflow-y: auto;
  place-items: center;
}
.pwl__card {
  display: flex;
  width: min(480px, 100%);
  padding: var(--sp-6);
  border: 1px solid var(--c-border);
  border-radius: 22px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-1);
  flex-direction: column;
  gap: var(--sp-3);
  text-align: center;
}
.pwl__title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 700;
}
.pwl__desc {
  margin: 0;
  color: var(--c-text-muted);
  font-size: var(--fs-sm);
  line-height: 1.7;
}
.code-lookup { margin-top: var(--sp-2); text-align: left; }
</style>
