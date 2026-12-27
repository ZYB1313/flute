<script setup lang="ts">
/**
 * 售卖渠道一键切换（v4.1.2）：爱发电 ⇄ 站内收款码。
 *
 * 四个开关一次写入，不会停在半开状态。切到收款码前先查收款码图片、售价和激活码
 * 存量，缺一样买家就下不了单。切换只影响新订单，爱发电回调始终可用，不会掉单。
 */
import { NAlert, NButton, NPopconfirm, useMessage } from "naive-ui";
import { computed, onMounted, ref } from "vue";

import { getAllConfig, getCodePoolStatus, putConfig } from "@/api/adminApi";
import { toApiError } from "@/api/client";

const emit = defineEmits<{ changed: [] }>();
const message = useMessage();

const loaded = ref(false);
const busy = ref(false);
const afdianOn = ref(false);
const manualOn = ref(false);
const missing = ref<{ manual: string[]; afdian: string[] }>({ manual: [], afdian: [] });

const target = computed<"manual" | "afdian">(() =>
  manualOn.value && !afdianOn.value ? "afdian" : "manual",
);
const current = computed(() => {
  if (afdianOn.value && manualOn.value) return "爱发电和收款码同时开启";
  if (manualOn.value) return "收款码";
  return afdianOn.value ? "爱发电" : "未开启";
});
const targetName = computed(() => (target.value === "manual" ? "收款码" : "爱发电"));
const blockers = computed(() => missing.value[target.value]);

async function load(): Promise<void> {
  try {
    const [cfg, pool] = await Promise.all([getAllConfig(), getCodePoolStatus()]);
    const map = new Map(cfg.items.map((i) => [i.key, i.value]));
    const on = (key: string): boolean => map.get(key) === true || map.get(key) === "true";
    const filled = (key: string): boolean => String(map.get(key) ?? "").trim() !== "";
    afdianOn.value = on("afdian_enabled");
    manualOn.value = on("manual_pay_enabled");
    missing.value = {
      manual: [
        ...(filled("manual_pay_qr_url") ? [] : ["收款二维码图片地址"]),
        ...(filled("manual_pay_price") ? [] : ["售价"]),
        ...(pool.available > 0 ? [] : ["可用激活码（在「支付订单」页生成）"]),
      ],
      afdian: filled("afdian_home_url") ? [] : ["爱发电主页地址"],
    };
    loaded.value = true;
  } catch (err) {
    message.error(toApiError(err).message);
  }
}

async function switchChannel(): Promise<void> {
  if (busy.value) return;
  const toManual = target.value === "manual";
  const name = targetName.value;
  busy.value = true;
  try {
    await putConfig({
      manual_pay_enabled: toManual,
      manual_pay_entry_visible: toManual,
      afdian_enabled: !toManual,
      afdian_entry_visible: !toManual,
    });
    message.success(`已切换到${name}`);
    await load();
    emit("changed");
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    busy.value = false;
  }
}

onMounted(load);
</script>

<template>
  <n-alert v-if="loaded" type="info" :bordered="false" class="scs" data-test="sales-channel">
    当前售卖渠道：<strong>{{ current }}</strong>
    <p v-if="blockers.length" class="scs__missing" data-test="sales-channel-missing">
      切换到{{ targetName }}前请先补齐：{{ blockers.join("、") }}。
    </p>
    <n-popconfirm v-else @positive-click="switchChannel">
      <template #trigger>
        <n-button
          size="small"
          type="primary"
          class="scs__btn"
          :loading="busy"
          data-test="sales-channel-switch"
        >
          切换到{{ targetName }}
        </n-button>
      </template>
      <template v-if="target === 'manual'">
        切换后用户改为站内扫码付款，赞助页不再出现爱发电字句。到账需要你在「支付订单」页逐单确认。
      </template>
      <template v-else>切换后用户改为前往爱发电赞助，站内扫码付款关闭。</template>
    </n-popconfirm>
  </n-alert>
</template>

<style scoped>
.scs {
  margin-bottom: var(--sp-3);
}
.scs__missing {
  margin: var(--sp-1) 0 0;
}
.scs__btn {
  margin-left: var(--sp-3);
}
</style>
