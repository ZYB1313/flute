<script setup lang="ts">
/**
 * 到期底部常驻悬浮条（v1.9 D8）。
 *
 * 点「稍后再用」后弹窗收缩为本条：文案「账号已到期 · 去激活」，
 * 点击重开弹窗。刷新页面或重新进入主界面必再次弹出（access store
 * 不持久化收缩态）。激活成功后立即消失。
 */
import { useAccessStore } from "@/stores/access";

const access = useAccessStore();
</script>

<template>
  <Teleport to="body">
    <button
      v-if="access.isExpired && access.collapsed && !access.modalOpen"
      type="button"
      class="tfb"
      data-test="trial-floating-bar"
      @click="access.reopenModal()"
    >
      账号已到期 · 去激活
    </button>
  </Teleport>
</template>

<style scoped>
.tfb {
  position: fixed;
  left: 50%;
  transform: translateX(-50%);
  bottom: 12px;
  z-index: 950;
  padding: 10px 22px;
  border-radius: 999px;
  border: 2px solid var(--c-accent);
  background: var(--c-bg-elev);
  color: var(--c-accent);
  font: inherit;
  font-weight: 700;
  font-size: var(--fs-sm);
  cursor: pointer;
  box-shadow: 0 8px 28px rgb(0 0 0 / 0.22);
  transition: transform 200ms ease;
}
.tfb:hover { transform: translateX(-50%) translateY(-2px); }
</style>
