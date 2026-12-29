<script setup lang="ts">
/**
 * 问题反馈弹窗。
 *
 * 只做一件事：把反馈邮箱**清楚地、可一键复制地**给到用户，并提供直接写信的
 * 入口。不自己做站内工单系统 —— 那需要后端表、通知、管理端列表，而站主当前
 * 的诉求只是「让用户找得到人」，一个邮箱就够，且不会积压无人处理的工单。
 *
 * 复制走 navigator.clipboard，失败时退回选中文本让用户手动复制：非 HTTPS
 * 环境下 clipboard API 不可用，直接报错会让用户以为功能坏了。
 */
import { NButton, NModal } from "naive-ui";
import { ref } from "vue";

import { FEEDBACK_EMAIL, feedbackMailto } from "@/constants/site";

const open = defineModel<boolean>({ required: true });
const copied = ref(false);
const copyFailed = ref(false);

async function copyEmail(): Promise<void> {
  copyFailed.value = false;
  try {
    await navigator.clipboard.writeText(FEEDBACK_EMAIL);
    copied.value = true;
    window.setTimeout(() => {
      copied.value = false;
    }, 2000);
  } catch {
    // 非安全上下文（http 局域网访问）下 clipboard 不可用。
    copyFailed.value = true;
  }
}
</script>

<template>
  <n-modal
    v-model:show="open"
    preset="card"
    title="问题反馈"
    :style="{ width: 'min(92vw, 460px)' }"
    :bordered="false"
    size="huge"
  >
    <p class="fb__lead">
      使用中遇到打不开、显示错乱、AI 答非所问，或者有想加的功能，都欢迎写信告诉我。
    </p>

    <div class="fb__box">
      <span class="fb__label">反馈邮箱</span>
      <code class="fb__addr" :class="{ 'fb__addr--select': copyFailed }">{{
        FEEDBACK_EMAIL
      }}</code>
      <div class="fb__actions">
        <n-button size="small" secondary @click="copyEmail">
          {{ copied ? "已复制" : "复制邮箱" }}
        </n-button>
        <n-button size="small" type="primary" tag="a" :href="feedbackMailto()">
          写邮件
        </n-button>
      </div>
      <p v-if="copyFailed" class="fb__hint">
        当前环境不支持自动复制，请长按或选中上面的邮箱手动复制。
      </p>
    </div>

    <p class="fb__tip">
      写信时带上「哪个页面 + 做了什么操作 + 期望结果」，有截图更好，这样能少走几轮来回。
    </p>
  </n-modal>
</template>

<style scoped>
.fb__lead {
  margin: 0 0 var(--sp-4);
  color: var(--c-text-secondary);
  font-size: var(--fs-sm);
  line-height: 1.7;
}

.fb__box {
  padding: var(--sp-4);
  border-radius: var(--radius-lg);
  border: 1px solid transparent;
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.fb__label {
  display: block;
  font-size: var(--fs-xs);
  color: var(--c-text-tertiary);
  margin-bottom: var(--sp-2);
}

.fb__addr {
  display: block;
  font-size: var(--fs-base);
  font-weight: 600;
  color: var(--c-text-primary);
  word-break: break-all;
  user-select: all;
}

/* 复制不可用时，明确提示这块文字是可以选中的。 */
.fb__addr--select {
  cursor: text;
}

.fb__actions {
  display: flex;
  gap: var(--sp-2);
  margin-top: var(--sp-3);
}

.fb__hint {
  margin: var(--sp-2) 0 0;
  font-size: var(--fs-xs);
  color: var(--c-warning, #f0a020);
}

.fb__tip {
  margin: var(--sp-4) 0 0;
  font-size: var(--fs-xs);
  color: var(--c-text-tertiary);
  line-height: 1.7;
}
</style>
