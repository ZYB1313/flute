<script setup lang="ts">
/**
 * 「已赞助？查询激活码」模块（v4.1.1）。
 *
 * 取代原来挂在全站的常驻浮窗：只放在赞助页，是页面里的普通内容，不再浮在界面上。
 * 查到后，未登录的带着激活码去注册，已登录（试用中）的直接激活。
 */
import { NButton, NInput, useMessage } from "naive-ui";
import { computed, ref } from "vue";
import { useRouter } from "vue-router";

import type { BuyerCode } from "@/api/adminTypes";
import { toApiError } from "@/api/client";
import { getMyCodes } from "@/api/siteApi";
import { useAccessStore } from "@/stores/access";
import { useAuthStore } from "@/stores/auth";
import { useSiteStore } from "@/stores/site";

const auth = useAuthStore();
const access = useAccessStore();
const site = useSiteStore();
const router = useRouter();
const message = useMessage();

const email = ref(auth.user?.email ?? "");
const codes = ref<BuyerCode[] | null>(null);
const looking = ref(false);
const activating = ref(false);
const errText = ref("");

const emailValid = computed(() => /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.value.trim()));

async function lookup(): Promise<void> {
  if (!emailValid.value || looking.value) return;
  looking.value = true;
  errText.value = "";
  codes.value = null;
  try {
    codes.value = (await getMyCodes(email.value.trim().toLowerCase())).codes ?? [];
  } catch (err) {
    errText.value = toApiError(err).message;
  } finally {
    looking.value = false;
  }
}

async function copy(code: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(code);
    message.success("激活码已复制");
  } catch {
    message.warning("复制失败，请长按激活码手动复制");
  }
}

async function use(code: string): Promise<void> {
  if (!auth.isSignedIn) {
    // 走 history state 而不是网址参数：激活码不该留在地址栏和访问日志里。
    void router.push({
      name: "login",
      state: { activationCode: code, email: email.value.trim() },
    });
    return;
  }
  activating.value = true;
  try {
    // 失败时 redeemCode 会抛出，不能只看返回值，否则按钮一直转圈。
    await auth.redeemCode(code);
    access.onActivated();
    message.success("激活成功");
    void router.push({ name: "home" });
  } catch {
    errText.value = auth.error ?? "激活失败，请稍后重试";
  } finally {
    activating.value = false;
  }
}
</script>

<template>
  <section class="clc" aria-labelledby="clc-title" data-test="code-lookup">
    <h2 id="clc-title" class="clc__title">已赞助？查询激活码</h2>
    <p v-if="site.config && !site.config.afdian_enabled" class="clc__hint">
      扫码付款的不需要激活码，直接用付款时填的邮箱登录。以前赞助过的，用当时留的邮箱查询。
    </p>
    <p v-else class="clc__hint">填写赞助时在“自定义信息”里留的邮箱。</p>
    <form class="clc__row" @submit.prevent="lookup">
      <n-input
        v-model:value="email"
        type="text"
        inputmode="email"
        size="large"
        placeholder="赞助时填写的邮箱"
        autocomplete="email"
        data-test="code-lookup-email"
      />
      <n-button
        size="large"
        secondary
        attr-type="submit"
        :disabled="!emailValid"
        :loading="looking"
        data-test="code-lookup-submit"
      >
        查询
      </n-button>
    </form>

    <p v-if="errText" class="clc__error" role="alert">{{ errText }}</p>
    <p v-else-if="codes && !codes.length" class="clc__hint" role="status" data-test="code-lookup-empty">
      没有查到激活码。请核对邮箱；刚赞助完的话，过几分钟再查一次。
    </p>
    <ul v-else-if="codes" class="clc__list">
      <li v-for="c in codes" :key="c.out_trade_no" class="clc__item">
        <code class="clc__code" data-test="code-lookup-value">{{ c.code }}</code>
        <span class="clc__actions">
          <n-button size="small" secondary @click="copy(c.code)">复制</n-button>
          <n-button
            size="small"
            type="primary"
            :loading="activating"
            data-test="code-lookup-use"
            @click="use(c.code)"
          >
            {{ auth.isSignedIn ? "立即激活" : "用它注册" }}
          </n-button>
        </span>
      </li>
    </ul>
  </section>
</template>

<style scoped>
.clc { display: flex; flex-direction: column; gap: var(--sp-2); padding-top: var(--sp-5); border-top: 1px solid var(--c-border); }
.clc__title { margin: 0; font-size: var(--fs-base); font-weight: 650; }
.clc__hint { margin: 0; font-size: var(--fs-sm); line-height: 1.6; color: var(--c-text-muted); }
.clc__error { margin: 0; font-size: var(--fs-sm); color: var(--c-danger); }
.clc__row { display: flex; gap: var(--sp-2); }
.clc__row :deep(.n-input) { flex: 1; min-width: 0; }
.clc__list { display: grid; gap: var(--sp-2); margin: 0; padding: 0; list-style: none; }
.clc__item {
  display: grid;
  gap: var(--sp-2);
  padding: var(--sp-3);
  border-radius: var(--r-md);
  background: var(--c-accent-soft);
  animation: clc-in 420ms cubic-bezier(0.3, 1.4, 0.5, 1) both;
}
.clc__code { font-weight: 700; word-break: break-all; user-select: all; color: var(--c-accent); }
.clc__actions { display: flex; gap: var(--sp-2); }
@keyframes clc-in { from { opacity: 0; transform: scale(0.92); } }
@media (prefers-reduced-motion: reduce) { .clc__item { animation: none; } }
</style>
