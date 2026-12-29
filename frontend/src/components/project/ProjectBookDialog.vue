<script setup lang="ts">
/**
 * Project-book manager. It only projects the existing local project store and
 * calls its existing select/delete actions; no data-model or flow changes.
 */
import { nextTick, onBeforeUnmount, ref, watch } from "vue";

import type { Project } from "@/stores/project";

const props = defineProps<{
  open: boolean;
  projects: Project[];
  activeId: string | null;
}>();
const emit = defineEmits<{
  "update:open": [value: boolean];
  select: [id: string];
  delete: [id: string];
}>();

const dialog = ref<HTMLElement | null>(null);
const closeButton = ref<HTMLButtonElement | null>(null);
const pendingDeleteId = ref<string | null>(null);
let previousOverflow = "";

function close(): void {
  if (pendingDeleteId.value) {
    pendingDeleteId.value = null;
    return;
  }
  emit("update:open", false);
}

function selectProject(id: string): void {
  emit("select", id);
  pendingDeleteId.value = null;
}

function askDelete(id: string): void {
  pendingDeleteId.value = id;
  void nextTick(() => {
    const confirm = dialog.value?.querySelector<HTMLButtonElement>(
      '[data-test="project-book-delete-confirm"]',
    );
    confirm?.focus();
  });
}

function confirmDelete(): void {
  const id = pendingDeleteId.value;
  if (!id) return;
  pendingDeleteId.value = null;
  emit("delete", id);
}

function resolvedCount(project: Project): number {
  return project.blockers.filter((item) => item.status === "resolved").length;
}

function onKeydown(event: KeyboardEvent): void {
  if (!props.open) return;
  if (event.key === "Escape") {
    event.preventDefault();
    close();
    return;
  }
  if (event.key !== "Tab" || !dialog.value) return;
  const focusable = Array.from(
    dialog.value.querySelectorAll<HTMLElement>(
      'button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])',
    ),
  ).filter((el) => el.getClientRects().length > 0);
  if (!focusable.length) return;
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

function clearSideEffects(): void {
  document.removeEventListener("keydown", onKeydown);
  document.body.style.overflow = previousOverflow;
}

watch(
  () => props.open,
  async (open) => {
    if (open) {
      pendingDeleteId.value = null;
      previousOverflow = document.body.style.overflow;
      document.body.style.overflow = "hidden";
      document.addEventListener("keydown", onKeydown);
      await nextTick();
      closeButton.value?.focus();
    } else {
      clearSideEffects();
    }
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  if (props.open) clearSideEffects();
});
</script>

<template>
  <Teleport to="body">
    <Transition name="book-modal">
      <div
        v-if="open"
        class="book-modal"
        data-test="project-book-dialog"
        @click.self="close"
      >
        <section
          ref="dialog"
          class="book-modal__card"
          role="dialog"
          aria-modal="true"
          aria-labelledby="project-book-title"
        >
          <header class="book-modal__head">
            <div>
              <span class="book-modal__eyebrow">我的项目本</span>
              <h2 id="project-book-title">管理项目本</h2>
              <p>共 {{ projects.length }} 个项目 · 保存在这台设备的浏览器里</p>
            </div>
            <button
              ref="closeButton"
              type="button"
              class="book-modal__close"
              aria-label="关闭项目管理"
              data-test="project-book-close"
              @click="close"
            >
              ×
            </button>
          </header>

          <div class="book-modal__body">
            <ul v-if="projects.length" class="book-modal__list" aria-label="项目本列表">
              <li
                v-for="item in projects"
                :key="item.id"
                class="book-modal__item"
                :class="{ 'is-current': item.id === activeId }"
                :data-test="`project-book-item-${item.id}`"
              >
                <div class="book-modal__item-line">
                  <div class="book-modal__item-copy">
                    <div class="book-modal__item-title">
                      <span>{{ item.title }}</span>
                      <span v-if="item.id === activeId" class="book-modal__current">当前</span>
                    </div>
                    <p>
                      <template v-if="item.source">{{ item.source }} · </template>
                      {{ item.blockers.length }} 个卡点 · 已解决 {{ resolvedCount(item) }} 个
                    </p>
                  </div>
                  <div class="book-modal__item-actions">
                    <button
                      type="button"
                      class="book-modal__btn"
                      :disabled="item.id === activeId"
                      :data-test="`project-book-open-${item.id}`"
                      @click="selectProject(item.id)"
                    >
                      {{ item.id === activeId ? "正在打开" : "打开" }}
                    </button>
                    <button
                      type="button"
                      class="book-modal__btn book-modal__btn--danger"
                      :data-test="`project-book-delete-${item.id}`"
                      @click="askDelete(item.id)"
                    >
                      删除
                    </button>
                  </div>
                </div>
                <div
                  v-if="pendingDeleteId === item.id"
                  class="book-modal__confirm"
                  role="alertdialog"
                  aria-label="确认删除项目"
                >
                  <p>
                    确认删除「{{ item.title }}」？它的卡点、演算草稿和项目日志会一起从本机删除，无法恢复。
                  </p>
                  <div class="book-modal__confirm-actions">
                    <button
                      type="button"
                      class="book-modal__btn"
                      data-test="project-book-delete-cancel"
                      @click="pendingDeleteId = null"
                    >
                      先不删
                    </button>
                    <button
                      type="button"
                      class="book-modal__btn book-modal__btn--danger-solid"
                      data-test="project-book-delete-confirm"
                      @click="confirmDelete"
                    >
                      确认删除
                    </button>
                  </div>
                </div>
              </li>
            </ul>
            <p v-else class="book-modal__empty">还没有项目本。关闭后点「新建项目」开始。</p>
          </div>

          <footer class="book-modal__foot">
            <span>删除只影响本机的项目本，不会影响平台 PBL 微项目的学习进度。</span>
            <button type="button" class="book-modal__done" @click="emit('update:open', false)">
              完成
            </button>
          </footer>
        </section>
      </div>
    </Transition>
  </Teleport>
</template>

<style scoped>
.book-modal {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-overlay) + 10);
  display: grid;
  place-items: center;
  padding: 16px;
  background: rgb(12 19 32 / 36%);
  backdrop-filter: blur(5px);
}

.book-modal__card {
  display: flex;
  flex-direction: column;
  width: min(34rem, 100%);
  max-height: min(76dvh, 640px);
  overflow: hidden;
  border: 1px solid var(--nm-edge);
  border-radius: 20px;
  background: var(--c-bg-elev);
  box-shadow: 0 28px 80px rgb(10 18 32 / 28%);
}

.book-modal__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 20px 20px 14px;
  border-bottom: 1px solid var(--c-border);
}

.book-modal__eyebrow {
  color: var(--c-project);
  font-size: 11px;
  font-weight: 700;
  letter-spacing: 0.08em;
}

.book-modal__head h2 {
  margin: 4px 0 0;
  color: var(--c-text);
  font-size: 21px;
  line-height: 1.35;
}

.book-modal__head p {
  margin: 4px 0 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.6;
}

.book-modal__close {
  display: grid;
  place-items: center;
  flex: none;
  width: 36px;
  height: 36px;
  padding: 0;
  border: 0;
  border-radius: 10px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font: inherit;
  font-size: 21px;
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.book-modal__close:hover {
  color: var(--c-text);
  background: var(--c-bg-hover);
}

.book-modal__body {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 10px 14px;
}

.book-modal__list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.book-modal__item {
  padding: 11px 11px 11px 13px;
  border: 1px solid var(--nm-edge);
  border-radius: 14px;
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.book-modal__item.is-current {
  border-color: color-mix(in srgb, var(--c-project) 45%, var(--c-border));
  background: color-mix(in srgb, var(--c-project) 7%, var(--c-bg-elev));
}

.book-modal__item-line {
  display: flex;
  align-items: center;
  gap: 12px;
}

.book-modal__item-copy {
  flex: 1;
  min-width: 0;
}

.book-modal__item-title {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 7px;
  color: var(--c-text);
  font-size: var(--fs-sm);
  font-weight: 650;
  overflow-wrap: anywhere;
}

.book-modal__current {
  padding: 1px 7px;
  border-radius: 999px;
  background: color-mix(in srgb, var(--c-project) 14%, transparent);
  color: var(--c-project);
  font-size: 10px;
  font-weight: 700;
}

.book-modal__item-copy p {
  margin: 3px 0 0;
  color: var(--c-text-faint);
  font-size: 11.5px;
  line-height: 1.5;
}

.book-modal__item-actions {
  display: flex;
  flex: none;
  align-items: center;
  gap: 6px;
}

.book-modal__btn {
  min-height: 34px;
  padding: 0 10px;
  border: 1px solid transparent;
  border-radius: 9px;
  background: var(--c-bg-sunken);
  color: var(--c-text-muted);
  font: inherit;
  font-size: var(--fs-xs);
  cursor: pointer;
  box-shadow: var(--nm-inset-sm);
}

.book-modal__btn:hover:not(:disabled) {
  border-color: var(--c-accent);
  color: var(--c-accent);
}

.book-modal__btn:disabled {
  opacity: 0.55;
  cursor: default;
}

.book-modal__btn--danger {
  color: var(--c-danger);
}

.book-modal__btn--danger:hover:not(:disabled) {
  border-color: var(--c-danger) !important;
  color: var(--c-danger) !important;
}

.book-modal__btn--danger-solid {
  border-color: var(--c-danger);
  background: var(--c-danger);
  color: #fff;
}

.book-modal__btn--danger-solid:hover:not(:disabled) {
  border-color: var(--c-danger) !important;
  color: #fff !important;
  filter: brightness(1.06);
}

.book-modal__confirm {
  margin-top: 10px;
  padding: 10px 11px;
  border: 1px solid color-mix(in srgb, var(--c-danger) 28%, var(--c-border));
  border-radius: 11px;
  background: color-mix(in srgb, var(--c-danger) 7%, var(--c-bg-elev));
}

.book-modal__confirm p {
  margin: 0;
  color: var(--c-text);
  font-size: var(--fs-xs);
  line-height: 1.65;
}

.book-modal__confirm-actions {
  display: flex;
  justify-content: flex-end;
  gap: 7px;
  margin-top: 8px;
}

.book-modal__empty {
  padding: 28px 14px;
  color: var(--c-text-faint);
  font-size: var(--fs-sm);
  text-align: center;
}

.book-modal__foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 18px;
  border-top: 1px solid var(--c-border);
  background: var(--c-bg-sunken);
  box-shadow: var(--nm-inset-sm);
}

.book-modal__foot span {
  color: var(--c-text-faint);
  font-size: 11.5px;
  line-height: 1.55;
}

.book-modal__done {
  flex: none;
  min-height: 34px;
  padding: 0 14px;
  border: 0;
  border-radius: 9px;
  background: var(--c-project);
  color: #fff;
  font: inherit;
  font-size: var(--fs-sm);
  font-weight: 650;
  cursor: pointer;
}

.book-modal-enter-active,
.book-modal-leave-active {
  transition: opacity 190ms ease;
}

.book-modal-enter-active .book-modal__card,
.book-modal-leave-active .book-modal__card {
  transition: transform 230ms cubic-bezier(0.22, 1, 0.36, 1), opacity 170ms ease;
}

.book-modal-enter-from,
.book-modal-leave-to {
  opacity: 0;
}

.book-modal-enter-from .book-modal__card,
.book-modal-leave-to .book-modal__card {
  opacity: 0;
  transform: translateY(10px) scale(0.975);
}

@media (max-width: 640px) {
  .book-modal {
    place-items: end center;
    padding: 10px;
  }
  .book-modal__card {
    width: 100%;
    max-height: 86dvh;
    border-radius: 20px;
  }
  .book-modal__item-line {
    align-items: flex-start;
    flex-direction: column;
  }
  .book-modal__item-actions {
    width: 100%;
    justify-content: flex-end;
  }
  .book-modal__foot {
    align-items: flex-end;
    flex-direction: column;
  }
  .book-modal__btn,
  .book-modal__close,
  .book-modal__done {
    min-height: 44px;
  }
}

@media (prefers-reduced-motion: reduce) {
  .book-modal-enter-active,
  .book-modal-leave-active,
  .book-modal-enter-active .book-modal__card,
  .book-modal-leave-active .book-modal__card {
    transition: none;
  }
}
</style>
