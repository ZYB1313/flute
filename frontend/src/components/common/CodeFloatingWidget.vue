<script setup lang="ts">
/**
 * Persistent activation-code widget (buyer-facing).
 *
 * Shows the buyer's live Afdian activation code in a highlighted floating card
 * until they register + log in with the bound email; after that it never shows
 * again (the backend marks the order REDEEMED on redemption, so the lookup
 * returns nothing, and we also hide it locally the moment a session exists).
 *
 * Persistence: the last known {email, code} lives in localStorage so the card
 * survives a refresh while the buyer is still unregistered. Auto-copy fires
 * once per code; a manual copy button is always available as a fallback for
 * browsers that block programmatic clipboard writes.
 */
import { NButton, useMessage } from "naive-ui";
import { computed, onMounted, ref, watch } from "vue";

import { getMyCodes } from "@/api/siteApi";
import { useAuthStore } from "@/stores/auth";
import { useSiteStore } from "@/stores/site";

const auth = useAuthStore();
const site = useSiteStore();
const message = useMessage();

const STORAGE_KEY = "kbsite.afdian.widget";

interface WidgetState {
  email: string;
  code: string;
}

const email = ref("");
const code = ref("");
const copied = ref(false);
const looking = ref(false);
/** Buyer chose to tuck the card away; it stays tucked until a new code arrives. */
const collapsed = ref(false);

const loggedIn = computed(() => !!auth.user);
const visible = computed(
  () => !!code.value && !loggedIn.value && !collapsed.value && site.config?.afdian_enabled,
);

function readStored(): WidgetState | null {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as WidgetState;
    if (parsed && typeof parsed.email === "string" && typeof parsed.code === "string") {
      return parsed;
    }
  } catch {
    // Privacy mode / corrupt JSON: fall through to empty state.
  }
  return null;
}

function persist(): void {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ email: email.value, code: code.value }));
  } catch {
    // Ignore: persistence is a convenience, not a requirement.
  }
}

function clearStored(): void {
  try {
    localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Ignore.
  }
}

async function copyCode(auto: boolean): Promise<void> {
  if (!code.value) return;
  try {
    await navigator.clipboard.writeText(code.value);
    copied.value = true;
    if (!auto) message.success("激活码已复制");
  } catch {
    if (!auto) message.warning("自动复制被浏览器拦截，请长按/选中激活码手动复制");
  }
}

/** Pull the live code for an email; hide + forget when the backend returns none. */
async function lookup(addr: string): Promise<void> {
  const target = addr.trim().toLowerCase();
  if (!target) return;
  looking.value = true;
  try {
    const res = await getMyCodes(target);
    const live = res.codes?.[0];
    if (live?.code) {
      const changed = live.code !== code.value;
      email.value = target;
      code.value = live.code;
      persist();
      if (changed) {
        collapsed.value = false;
        copied.value = false;
      }
      // Auto-copy once per displayed code, even when the stored copy already
      // matched (a refresh must still land the code on the clipboard).
      if (!copied.value) void copyCode(true);
    } else {
      // No live code: either never bought, or already redeemed. Either way the
      // card must not show a dead code.
      code.value = "";
      clearStored();
    }
  } catch {
    // Network/rate-limit: keep whatever we already had stored.
  } finally {
    looking.value = false;
  }
}

function onLookup(): void {
  void lookup(email.value);
}

onMounted(() => {
  const stored = readStored();
  if (stored) {
    email.value = stored.email;
    code.value = stored.code;
  }
  // Refresh from the backend so a redeemed code disappears even if the local
  // copy predates the redemption.
  if (email.value && !loggedIn.value) void lookup(email.value);
});

// The moment a session exists (register or login), the code must never show.
watch(loggedIn, (now) => {
  if (now) {
    code.value = "";
    clearStored();
  }
});
</script>

<template>
  <div v-if="visible" class="cfw" data-test="code-widget" role="status">
    <div class="cfw__head">
      <span class="cfw__title">你的激活码</span>
      <button class="cfw__tuck" type="button" data-test="code-widget-tuck" @click="collapsed = true">
        收起
      </button>
    </div>
    <code class="cfw__code" data-test="code-widget-value">{{ code }}</code>
    <p class="cfw__hint">
      注册/登录时填写此码。登录成功后本浮窗将不再显示。
    </p>
    <div class="cfw__actions">
      <NButton size="small" type="primary" data-test="code-widget-copy" @click="copyCode(false)">
        {{ copied ? "已复制" : "复制激活码" }}
      </NButton>
    </div>
  </div>

  <!-- Unregistered buyer without a stored code: look it up by email. -->
  <div v-else-if="!loggedIn && site.config?.afdian_enabled" class="cfw cfw--lookup" data-test="code-widget-lookup">
    <span class="cfw__title">已购买？查我的激活码</span>
    <div class="cfw__row">
      <input
        v-model="email"
        class="cfw__input"
        type="email"
        placeholder="购买时填写的邮箱"
        data-test="code-widget-email"
        @keyup.enter="onLookup"
      />
      <NButton size="small" :loading="looking" data-test="code-widget-lookup-btn" @click="onLookup">
        查询
      </NButton>
    </div>
  </div>
</template>

<style scoped>
.cfw {
  position: fixed;
  right: 16px;
  bottom: 16px;
  z-index: 950;
  width: 280px;
  padding: 14px 16px;
  border-radius: 12px;
  background: var(--c-surface, #fff);
  border: 2px solid var(--c-accent, #2f6feb);
  box-shadow: 0 8px 28px rgb(0 0 0 / 0.22);
}
.cfw__head {
  display: flex;
  justify-content: space-between;
  align-items: center;
}
.cfw__title {
  font-weight: 700;
  color: var(--c-accent, #2f6feb);
}
.cfw__tuck {
  border: none;
  background: none;
  color: var(--c-text-muted, #888);
  cursor: pointer;
  font-size: 12px;
}
.cfw__code {
  display: block;
  margin: 10px 0 6px;
  padding: 8px 10px;
  border-radius: 8px;
  background: color-mix(in srgb, var(--c-accent, #2f6feb) 12%, transparent);
  color: var(--c-accent, #2f6feb);
  font-weight: 700;
  font-size: 15px;
  letter-spacing: 0.5px;
  user-select: all;
  word-break: break-all;
}
.cfw__hint {
  margin: 0 0 10px;
  font-size: 12px;
  color: var(--c-text-muted, #888);
}
.cfw__actions {
  display: flex;
  gap: 8px;
}
.cfw--lookup {
  width: 260px;
}
.cfw__row {
  display: flex;
  gap: 6px;
  margin-top: 8px;
}
.cfw__input {
  flex: 1;
  min-width: 0;
  padding: 6px 8px;
  border-radius: 6px;
  border: 1px solid var(--c-border, #ccc);
  background: var(--c-surface, #fff);
  color: var(--c-text, #222);
}
</style>