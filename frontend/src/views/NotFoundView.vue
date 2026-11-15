<script setup lang="ts">
/**
 * Unknown route (404).
 *
 * Distinguishes the two cases a user actually hits: a mistyped or stale URL
 * while signed in, versus an unauthenticated visitor who bookmarked a document
 * link. Offering "登录" in the second case is the difference between a dead end
 * and getting them to the content they came for.
 */
import { NButton } from "naive-ui";
import { computed } from "vue";
import { useRouter } from "vue-router";

import EmptyState from "@/components/common/EmptyState.vue";
import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();
const router = useRouter();

const description = computed(() =>
  auth.isSignedIn
    ? "你访问的地址不存在，或对应的内容已被移除。"
    : "你访问的地址不存在。如果这是一个文档链接，请先登录后重试。",
);

function goHome(): void {
  void router.push({ name: "home" });
}

function goLogin(): void {
  void router.push({ name: "login" });
}
</script>

<template>
  <div class="not-found">
    <EmptyState
      variant="no-result"
      title="页面不存在"
      :description="description"
    >
      <template #action>
        <n-button v-if="auth.isSignedIn" type="primary" @click="goHome">
          返回知识库
        </n-button>
        <n-button v-else type="primary" @click="goLogin">去登录</n-button>
      </template>
    </EmptyState>
  </div>
</template>

<style scoped>
.not-found {
  min-height: 100%;
  display: grid;
  place-content: center;
  padding: var(--sp-7) var(--sp-5);
}
</style>
