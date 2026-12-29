<script setup lang="ts">
/**
 * V2.1.2（需求2/3/4）：昵称设置浮窗。
 *
 * 三个入口共用：新用户首进主页自动弹、首页大字虚线点击弹、
 * 头像-设置里的「修改」弹。昵称绑定账号（服务端 users.username，
 * V2.2.0 起可共用、不唯一），不是本机偏好——所以保存走 auth.setNickname
 * 而非 ui store。
 *
 * 视觉纪律：与 UserSettingsDialog 同配方——tokens 明暗双主题、
 * 340ms 进入/200ms 离开 scale(0.92)、reduced-motion 全关、触控 ≥44px。
 */
import { ref, watch } from "vue";

import { useAuthStore } from "@/stores/auth";

const open = defineModel<boolean>("open", { default: false });
const emit = defineEmits<{ skip: [] }>();

const auth = useAuthStore();

/** 输入草稿：打开时预填当前昵称（未设置为空串）。 */
const draft = ref("");
/** 保存中（防连点）。 */
const saving = ref(false);
/** 失败的人话原因（网络/校验等服务端文案）；成功/关闭时清空。 */
const error = ref<string | null>(null);

watch(
  open,
  (v) => {
    if (v) {
      draft.value = auth.user?.nickname ?? "";
      error.value = null;
      document.addEventListener("keydown", onKey);
    } else {
      document.removeEventListener("keydown", onKey);
    }
  },
  { immediate: true },
);

function onKey(e: KeyboardEvent): void {
  if (e.key === "Escape") open.value = false;
}

async function save(): Promise<void> {
  const value = draft.value.trim();
  if (!value || saving.value) return;
  saving.value = true;
  error.value = null;
  try {
    await auth.setNickname(value);
    open.value = false;
  } catch (err) {
    error.value = err instanceof Error ? err.message : "保存失败，请稍后再试";
  } finally {
    saving.value = false;
  }
}

/** 跳过：不设置也不报错，由调用方决定记不记「已跳过」。 */
function skip(): void {
  emit("skip");
  open.value = false;
}
</script>

<template>
  <Teleport to="body">
    <Transition name="nick-pop">
      <div
        v-if="open"
        class="nick-overlay"
        data-test="nickname-overlay"
        @click.self="open = false"
      >
        <div
          class="nick-card"
          role="dialog"
          aria-modal="true"
          aria-label="设置昵称"
          data-test="nickname-dialog"
        >
          <h3 class="nick-title">设置昵称</h3>
          <p class="nick-hint" data-test="nickname-hint">
            首页会用昵称称呼你，建议取一个简短的昵称（8 个字以内，最长 20 字）。
          </p>
          <input
            v-model="draft"
            class="nick-input"
            type="text"
            maxlength="20"
            placeholder="比如：小明"
            aria-label="昵称"
            data-test="nickname-input"
            @keyup.enter="save"
          />
          <p v-if="error" class="nick-error" data-test="nickname-error">{{ error }}</p>
          <div class="nick-actions">
            <button
              type="button"
              class="nick-btn nick-btn--skip"
              data-test="nickname-skip"
              @click="skip"
            >
              跳过
            </button>
            <button
              type="button"
              class="nick-btn nick-btn--save"
              :disabled="!draft.trim() || saving"
              data-test="nickname-save"
              @click="save"
            >
              {{ saving ? "保存中…" : "保存" }}
            </button>
          </div>
        </div>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.nick-overlay {
  position: fixed;
  inset: 0;
  /* 高于设置弹窗（+60），从设置里打开时盖在其上。 */
  z-index: calc(var(--z-overlay) + 70);
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  background: color-mix(in srgb, var(--c-bg-sunken) 62%, transparent);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}

.nick-card {
  width: min(400px, 100%);
  padding: var(--sp-5);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-3);
  display: flex;
  flex-direction: column;
  gap: var(--sp-3);
}

.nick-title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 700;
  color: var(--c-text);
}

.nick-hint {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-text-muted);
  line-height: var(--lh-prose);
}

.nick-input {
  min-height: 44px;
  padding: 0 var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font-size: var(--fs-base);
  font-family: inherit;
  box-shadow: var(--nm-inset-sm);
}

.nick-input:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 1px;
}

.nick-error {
  margin: 0;
  font-size: var(--fs-sm);
  color: var(--c-danger, #c0392b);
  line-height: var(--lh-prose);
}

.nick-actions {
  display: flex;
  justify-content: flex-end;
  gap: var(--sp-3);
  margin-top: var(--sp-2);
}

.nick-btn {
  min-height: 44px;
  padding: 0 var(--sp-5);
  border-radius: 999px;
  font-size: var(--fs-base);
  font-weight: 650;
  font-family: inherit;
  cursor: pointer;
  transition:
    background-color 200ms ease,
    border-color 200ms ease,
    color 200ms ease;
}

.nick-btn--skip {
  border: 1px solid var(--c-border-strong);
  background: transparent;
  color: var(--c-text-muted);
}

.nick-btn--skip:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.nick-btn--save {
  border: 1px solid var(--c-accent);
  background: var(--c-accent);
  color: var(--c-text-inverse);
}

.nick-btn--save:hover:not(:disabled) {
  background: var(--c-accent-hover);
  border-color: var(--c-accent-hover);
}

.nick-btn--save:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.nick-btn:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: 2px;
}

/* 面板动效规范：340ms 放大进入 / 200ms 缩小离开；reduced-motion 全关。 */
.nick-pop-enter-active {
  transition: opacity 340ms ease-out;
}

.nick-pop-enter-active .nick-card {
  transition: transform 340ms ease-out;
}

.nick-pop-leave-active {
  transition: opacity 200ms ease-in;
}

.nick-pop-leave-active .nick-card {
  transition: transform 200ms ease-in;
}

.nick-pop-enter-from,
.nick-pop-leave-to {
  opacity: 0;
}

.nick-pop-enter-from .nick-card,
.nick-pop-leave-to .nick-card {
  transform: scale(0.92);
}

@media (prefers-reduced-motion: reduce) {
  .nick-pop-enter-active,
  .nick-pop-leave-active,
  .nick-pop-enter-active .nick-card,
  .nick-pop-leave-active .nick-card {
    transition: none;
  }
}
</style>