<script setup lang="ts">
/**
 * V2.1.1（契约14）：用户设置弹窗 —— 头像菜单「设置」入口。
 *
 * 两组偏好，全部即时生效并持久化：
 * * 字号三档：复用 ui.FONT_SIZES（small15/medium17/large19），与顶栏
 *   「字号」循环按钮共享同一状态（kbsite.ui.font）。
 * * 字体族四档：系统默认/衬线宋体/黑体/楷体（kbsite.ui.fontfamily）；
 *   ReaderLayout 把选择写成 --prose-font，base.css body 引用它。
 *
 * 视觉纪律：全部走 tokens（明暗双主题）；面板动效 340ms 进入/200ms 离开，
 * prefers-reduced-motion 全关；触控目标 ≥44px。
 */
import { onBeforeUnmount, ref, watch } from "vue";

import NicknameDialog from "@/components/NicknameDialog.vue";
import {
  FONT_FAMILY_LABELS,
  FONT_FAMILY_STACKS,
  FONT_SIZES,
  useUiStore,
  type FontFamily,
} from "@/stores/ui";
import { useAuthStore } from "@/stores/auth";

const open = defineModel<boolean>("open", { default: false });
const ui = useUiStore();
const auth = useAuthStore();

/** V2.1.2（需求3）：昵称修改浮窗（盖在本弹窗之上）。 */
const nicknameOpen = ref(false);

const SCALE_OPTIONS = [
  { value: "small", label: "小" },
  { value: "medium", label: "中" },
  { value: "large", label: "大" },
] as const;

const FAMILY_OPTIONS: FontFamily[] = ["system", "serif", "hei", "kai"];

/** 预览行字体：系统默认档继承 body 原栈。 */
function familyPreviewStyle(family: FontFamily): Record<string, string> {
  return family === "system" ? {} : { fontFamily: FONT_FAMILY_STACKS[family] };
}

function onKey(e: KeyboardEvent): void {
  if (e.key === "Escape") open.value = false;
}

watch(
  open,
  (v) => {
    if (v) document.addEventListener("keydown", onKey);
    else document.removeEventListener("keydown", onKey);
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  document.removeEventListener("keydown", onKey);
});
</script>

<template>
  <Teleport to="body">
    <Transition name="uset-pop">
      <div
        v-if="open"
        class="uset-overlay"
        data-test="user-settings-overlay"
        @click.self="open = false"
      >
        <div
          class="uset-card"
          role="dialog"
          aria-modal="true"
          aria-label="设置"
          data-test="user-settings-dialog"
        >
          <header class="uset-head">
            <h3 class="uset-title">设置</h3>
            <button
              type="button"
              class="uset-close"
              aria-label="关闭"
              data-test="user-settings-close"
              @click="open = false"
            >
              ×
            </button>
          </header>

          <!-- V2.1.2（需求3/4）：昵称绑定账号，与本机偏好分开说明。 -->
          <section class="uset-group" aria-label="昵称" data-test="settings-nickname">
            <h4 class="uset-group-title">昵称</h4>
            <div class="uset-nickname-row">
              <span class="uset-nickname-value">
                {{ auth.user?.nickname || "未设置（首页暂用邮箱称呼你）" }}
              </span>
              <button
                type="button"
                class="uset-nickname-edit"
                data-test="settings-nickname-edit"
                @click="nicknameOpen = true"
              >
                {{ auth.user?.nickname ? "修改" : "设置昵称" }}
              </button>
            </div>
          </section>

          <section class="uset-group" aria-label="字号">
            <h4 class="uset-group-title">字号</h4>
            <div class="uset-options">
              <button
                v-for="opt in SCALE_OPTIONS"
                :key="opt.value"
                type="button"
                class="uset-option"
                :class="{ 'uset-option--on': ui.fontScale === opt.value }"
                :aria-pressed="ui.fontScale === opt.value"
                :data-test="`settings-font-${opt.value}`"
                @click="ui.setFontScale(opt.value)"
              >
                <span class="uset-option-label">{{ opt.label }}</span>
                <span class="uset-option-meta">{{ FONT_SIZES[opt.value] }}px</span>
              </button>
            </div>
          </section>

          <section class="uset-group" aria-label="字体">
            <h4 class="uset-group-title">字体</h4>
            <div class="uset-options uset-options--family">
              <button
                v-for="family in FAMILY_OPTIONS"
                :key="family"
                type="button"
                class="uset-option"
                :class="{ 'uset-option--on': ui.fontFamily === family }"
                :aria-pressed="ui.fontFamily === family"
                :data-test="`settings-family-${family}`"
                @click="ui.setFontFamily(family)"
              >
                <span class="uset-option-label" :style="familyPreviewStyle(family)">
                  {{ FONT_FAMILY_LABELS[family] }}
                </span>
                <span class="uset-option-meta" :style="familyPreviewStyle(family)">
                  新的学习
                </span>
              </button>
            </div>
          </section>

          <p class="uset-note">
            昵称保存在账号上，换设备登录也在；字号与字体偏好保存在本机，下次打开自动恢复。
          </p>
        </div>
      </div>
    </Transition>
  </Teleport>

  <!-- V2.1.2（需求3）：昵称修改浮窗，自带 Teleport，z-index 高于本弹窗。
       放在外层 Teleport 之外：设置弹窗关闭时其传送内容被卸载，嵌套在内
       会在卸载期触发目标缺失告警。 -->
  <NicknameDialog v-model:open="nicknameOpen" />
</template>

<style scoped>
.uset-overlay {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-overlay) + 60);
  display: grid;
  place-items: center;
  padding: var(--sp-4);
  background: color-mix(in srgb, var(--c-bg-sunken) 62%, transparent);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
}

.uset-card {
  width: min(440px, 100%);
  max-height: min(80vh, 560px);
  overflow-y: auto;
  padding: var(--sp-5);
  border: 1px solid var(--nm-edge);
  border-radius: 16px;
  background: var(--c-bg-elev);
  box-shadow: var(--shadow-3);
  display: flex;
  flex-direction: column;
  gap: var(--sp-4);
}

.uset-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
}

.uset-title {
  margin: 0;
  font-size: var(--fs-lg);
  font-weight: 700;
  color: var(--c-text);
}

.uset-close {
  width: 44px;
  height: 44px;
  border: 1px solid transparent;
  border-radius: 50%;
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font-size: var(--fs-lg);
  cursor: pointer;
  display: grid;
  place-items: center;
  box-shadow: var(--nm-inset-sm);
}

.uset-close:hover {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.uset-group {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
}

.uset-group-title {
  margin: 0;
  font-size: var(--fs-sm);
  font-weight: 650;
  color: var(--c-text-muted);
}

.uset-nickname-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: var(--sp-3);
  padding: var(--sp-2) var(--sp-3);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.uset-nickname-value {
  min-width: 0;
  overflow-wrap: anywhere;
  font-size: var(--fs-base);
  color: var(--c-text);
}

.uset-nickname-edit {
  flex: none;
  min-height: 44px;
  padding: 0 var(--sp-4);
  border: 1px solid var(--c-accent);
  border-radius: 999px;
  background: transparent;
  color: var(--c-accent);
  font-size: var(--fs-sm);
  font-weight: 650;
  font-family: inherit;
  cursor: pointer;
  transition: background-color 160ms ease;
}

.uset-nickname-edit:hover {
  background: var(--c-accent-soft);
}

.uset-options {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: var(--sp-2);
}

.uset-options--family {
  grid-template-columns: repeat(2, 1fr);
}

.uset-option {
  min-height: 44px;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 2px;
  padding: var(--sp-2);
  border: 1px solid transparent;
  border-radius: var(--r-md);
  background: var(--c-bg-sunken);
  color: var(--c-text);
  font: inherit;
  cursor: pointer;
  transition:
    border-color 160ms ease,
    background-color 160ms ease;
  box-shadow: var(--nm-inset-sm);
}

.uset-option:hover {
  border-color: var(--c-border-strong);
}

.uset-option--on {
  border-color: var(--c-accent);
  background: var(--c-accent-soft);
  color: var(--c-accent);
}

.uset-option-label {
  font-size: var(--fs-base);
  font-weight: 650;
}

.uset-option-meta {
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
}

.uset-option--on .uset-option-meta {
  color: var(--c-accent);
}

.uset-note {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-faint);
  line-height: var(--lh-prose);
}

/* 面板动效规范：340ms 放大进入 / 200ms 缩小离开；reduced-motion 全关。 */
.uset-pop-enter-active {
  transition: opacity 340ms ease-out;
}

.uset-pop-enter-active .uset-card {
  transition: transform 340ms ease-out;
}

.uset-pop-leave-active {
  transition: opacity 200ms ease-in;
}

.uset-pop-leave-active .uset-card {
  transition: transform 200ms ease-in;
}

.uset-pop-enter-from,
.uset-pop-leave-to {
  opacity: 0;
}

.uset-pop-enter-from .uset-card,
.uset-pop-leave-to .uset-card {
  transform: scale(0.92);
}

@media (prefers-reduced-motion: reduce) {
  .uset-pop-enter-active,
  .uset-pop-leave-active,
  .uset-pop-enter-active .uset-card,
  .uset-pop-leave-active .uset-card {
    transition: none;
  }
}
</style>
