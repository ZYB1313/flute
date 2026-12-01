<script setup lang="ts">
/**
 * 「已赞助，查询激活码」浮窗（v1.9 需求五）。
 *
 * 按后台配置的凭据类型出一个输入框 + 提交。命中且未兑换 → 展示激活码
 * + 复制 +「立即激活」（走现有兑换逻辑，激活后弹窗流闭环）；已兑换 →
 * 提示已使用；未命中 → 统一文案，不暗示存在。同 IP 每日 5 次限流由后端
 * 执行，超限提示稍后再试。
 */
import { computed, ref, watch } from "vue";
import { NButton, NInput, NSpin } from "naive-ui";

import { getSponsorConfig, lookupSponsorCode, type SponsorLookupOut } from "@/api/sponsor";
import { toApiError } from "@/api/client";
import { useAuthStore } from "@/stores/auth";

const open = defineModel<boolean>("open", { default: false });
const emit = defineEmits<{ activated: [] }>();
const auth = useAuthStore();

const credentialType = ref<"order_no" | "email">("order_no");
const credential = ref("");
const busy = ref(false);
const result = ref<SponsorLookupOut | null>(null);
const errText = ref("");
const copied = ref(false);
const activating = ref(false);

const placeholder = computed(() =>
  credentialType.value === "email" ? "赞助时填写的邮箱" : "赞助时的订单号",
);
const canSubmit = computed(() => credential.value.trim().length > 0 && !busy.value);

watch(open, async (isOpen) => {
  if (!isOpen) return;
  credential.value = "";
  result.value = null;
  errText.value = "";
  copied.value = false;
  try {
    const cfg = await getSponsorConfig();
    credentialType.value = cfg.credential_type;
  } catch {
    credentialType.value = "order_no";
  }
}, { immediate: true });

async function submit(): Promise<void> {
  if (!canSubmit.value) return;
  busy.value = true;
  errText.value = "";
  result.value = null;
  try {
    result.value = await lookupSponsorCode(credential.value.trim());
  } catch (err) {
    const apiErr = toApiError(err);
    errText.value = apiErr.httpStatus === 429 ? "查询过于频繁，请稍后再试" : apiErr.message;
  } finally {
    busy.value = false;
  }
}

async function copyCode(): Promise<void> {
  if (!result.value?.code) return;
  try {
    await navigator.clipboard.writeText(result.value.code);
    copied.value = true;
  } catch {
    copied.value = false;
  }
}

/** 立即激活：已登录走兑换；未登录引导去激活码注册。 */
async function activate(): Promise<void> {
  if (!result.value?.code) return;
  if (!auth.isSignedIn) {
    errText.value = "请先登录或注册，再激活该码";
    return;
  }
  activating.value = true;
  const ok = await auth.redeemCode(result.value.code);
  activating.value = false;
  if (ok) {
    emit("activated");
    open.value = false;
  } else {
    errText.value = auth.error ?? "激活失败，请重试";
  }
}
</script>

<template>
  <Teleport to="body">
    <transition name="sld-fade">
      <div v-if="open" class="sld-overlay" data-test="sponsor-lookup" @click.self="open = false">
        <div class="sld-modal" role="dialog" aria-label="查询激活码">
          <div class="sld-head">
            <h3 class="sld-title">已赞助，查询激活码</h3>
            <button type="button" class="sld-close" aria-label="关闭" @click="open = false">×</button>
          </div>
          <p class="sld-hint">填写与赞助时完全一致的{{ credentialType === "email" ? "邮箱" : "订单号" }}，精确查询。</p>
          <n-input v-model:value="credential" :placeholder="placeholder" size="large" data-test="sponsor-credential" />
          <n-button type="primary" block :disabled="!canSubmit" :loading="busy" data-test="sponsor-submit" @click="submit">
            查询
          </n-button>
          <n-spin v-if="busy" :size="18" />
          <p v-if="errText" class="sld-error" role="alert">{{ errText }}</p>

          <template v-if="result">
            <!-- 命中且未兑换：展示码 + 复制 + 立即激活 -->
            <div v-if="result.code" class="sld-code-box" data-test="sponsor-code">
              <code class="sld-code">{{ result.code }}</code>
              <div class="sld-code-actions">
                <n-button size="small" secondary @click="copyCode">{{ copied ? "已复制" : "复制" }}</n-button>
                <n-button size="small" type="primary" :loading="activating" data-test="sponsor-activate" @click="activate">
                  立即激活
                </n-button>
              </div>
            </div>
            <!-- 已兑换 / 待发放 / 未命中：统一文案 -->
            <p v-else class="sld-message" data-test="sponsor-message">{{ result.message }}</p>
          </template>
        </div>
      </div>
    </transition>
  </Teleport>
</template>

<style scoped>
.sld-overlay {
  position: fixed;
  inset: 0;
  z-index: 1100;
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  background: rgba(4, 6, 12, 0.55);
  backdrop-filter: blur(6px);
}
.sld-modal {
  width: min(420px, 100%);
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
.sld-head { display: flex; align-items: center; justify-content: space-between; }
.sld-title { margin: 0; font-size: var(--fs-md); font-weight: 700; }
.sld-close { border: 0; background: none; font-size: 22px; color: var(--c-text-muted); cursor: pointer; }
.sld-hint { margin: 0; font-size: var(--fs-xs); color: var(--c-text-muted); }
.sld-error { margin: 0; font-size: var(--fs-sm); color: var(--c-danger, #d4380d); }
.sld-message { margin: 0; font-size: var(--fs-sm); color: var(--c-text-muted); line-height: 1.6; }
.sld-code-box {
  padding: var(--sp-3);
  border-radius: var(--r-md);
  background: color-mix(in srgb, var(--c-accent) 10%, transparent);
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}
.sld-code { font-size: var(--fs-md); font-weight: 700; letter-spacing: 0.04em; word-break: break-all; }
.sld-code-actions { display: flex; gap: var(--sp-2); }
.sld-fade-enter-active, .sld-fade-leave-active { transition: opacity 220ms ease; }
.sld-fade-enter-from, .sld-fade-leave-to { opacity: 0; }
</style>
