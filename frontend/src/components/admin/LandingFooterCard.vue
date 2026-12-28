<script setup lang="ts">
/**
 * v4.2.0 后台：官网宣传页页脚（标题、联系方式条目、二维码）。
 *
 * 独立保存，不跟随下方「保存配置」：页脚是一个整体 JSON（landing_footer），
 * 二维码走单独的上传接口。没改过时显示的就是宣传页现在的内容。
 */
import { NButton, NCard, NFormItem, NInput, useMessage } from "naive-ui";
import { onMounted, reactive, ref } from "vue";

import {
  getLandingFooter,
  resetLandingQr,
  saveLandingFooter,
  uploadLandingQr,
  type LandingContact,
} from "@/api/adminApi";
import { toApiError } from "@/api/client";

/** 宣传页自带的默认二维码（与静态页内联的同一张）。 */
const DEFAULT_QR = "/home/qq-qr.jpg";
const MAX_ITEMS = 12;

const message = useMessage();
const title = ref("");
const items = reactive<LandingContact[]>([]);
const qrUrl = ref("");
const loading = ref(true);
const saving = ref(false);
const uploading = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);

async function load(): Promise<void> {
  loading.value = true;
  try {
    const f = await getLandingFooter();
    title.value = f.title;
    items.splice(0, items.length, ...f.items.map((i) => ({ ...i })));
    qrUrl.value = f.qr_url;
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    loading.value = false;
  }
}
onMounted(load);

function add(): void {
  if (items.length < MAX_ITEMS) items.push({ label: "", value: "", url: "" });
}

function move(i: number, delta: number): void {
  const j = i + delta;
  if (j < 0 || j >= items.length) return;
  const [it] = items.splice(i, 1);
  items.splice(j, 0, it!);
}

async function save(): Promise<void> {
  saving.value = true;
  try {
    await saveLandingFooter({
      title: title.value.trim(),
      items: items
        .map((i) => ({ label: i.label.trim(), value: i.value.trim(), url: i.url.trim() }))
        .filter((i) => i.label || i.value),
    });
    await load();
    message.success("已保存，宣传页刷新后生效");
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    saving.value = false;
  }
}

async function onFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = "";
  if (!file) return;
  uploading.value = true;
  try {
    qrUrl.value = (await uploadLandingQr(file)).qr_url;
    message.success("二维码已更换");
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    uploading.value = false;
  }
}

async function resetQr(): Promise<void> {
  uploading.value = true;
  try {
    qrUrl.value = (await resetLandingQr()).qr_url;
    message.success("已恢复默认二维码");
  } catch (err) {
    message.error(toApiError(err).message);
  } finally {
    uploading.value = false;
  }
}
</script>

<template>
  <n-card id="cfg-landing" class="cfg__card" title="官网宣传页页脚" size="small" data-test="cfg-landing">
    <div class="lf" :aria-busy="loading">
      <div class="lf__qr">
        <img :src="qrUrl || DEFAULT_QR" alt="宣传页二维码" data-test="landing-qr-preview" />
        <span class="lf__qr-tag">{{ qrUrl ? "已上传" : "默认" }}</span>
        <input
          ref="fileInput"
          type="file"
          accept="image/png,image/jpeg,image/webp"
          hidden
          data-test="landing-qr-input"
          @change="onFile"
        />
        <n-button size="small" :loading="uploading" @click="fileInput?.click()">更换二维码</n-button>
        <n-button v-if="qrUrl" size="small" quaternary :disabled="uploading" @click="resetQr">
          恢复默认
        </n-button>
      </div>

      <div class="lf__form">
        <n-form-item label="标题" :show-feedback="false">
          <n-input v-model:value="title" maxlength="40" placeholder="联系我们" data-test="landing-title" />
        </n-form-item>

        <p class="lf__label">联系方式</p>
        <ul class="lf__rows">
          <li v-for="(it, i) in items" :key="i" class="lf__row" data-test="landing-row">
            <n-input v-model:value="it.label" maxlength="40" placeholder="名称，如：邮箱：" />
            <n-input v-model:value="it.value" maxlength="200" placeholder="内容，如：flute1266@qq.com" />
            <n-input v-model:value="it.url" placeholder="链接（可选，https:// 或 mailto:）" />
            <span class="lf__ops">
              <n-button size="tiny" quaternary :disabled="i === 0" aria-label="上移" @click="move(i, -1)">↑</n-button>
              <n-button size="tiny" quaternary :disabled="i === items.length - 1" aria-label="下移" @click="move(i, 1)">↓</n-button>
              <n-button size="tiny" quaternary type="error" aria-label="删除" @click="items.splice(i, 1)">删除</n-button>
            </span>
          </li>
        </ul>
        <div class="lf__actions">
          <n-button size="small" dashed :disabled="items.length >= MAX_ITEMS" data-test="landing-add" @click="add">
            添加一条
          </n-button>
          <n-button size="small" type="primary" :loading="saving" data-test="landing-save" @click="save">
            保存页脚
          </n-button>
        </div>
      </div>
    </div>
  </n-card>
</template>

<style scoped>
.lf {
  display: grid;
  grid-template-columns: 160px 1fr;
  gap: var(--sp-5);
  align-items: start;
}
.lf__qr {
  display: grid;
  justify-items: center;
  gap: var(--sp-2);
  position: relative;
}
.lf__qr img {
  width: 150px;
  height: auto;
  border-radius: 8px;
  border: 1px solid var(--c-border);
  background: #fff;
}
.lf__qr-tag {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}
.lf__label {
  margin: var(--sp-3) 0 var(--sp-2);
  font-size: var(--fs-sm);
  color: var(--c-text);
}
.lf__rows {
  display: grid;
  gap: var(--sp-2);
  margin: 0;
  padding: 0;
  list-style: none;
}
.lf__row {
  display: grid;
  grid-template-columns: 1fr 1.6fr 1.6fr auto;
  gap: var(--sp-2);
  align-items: center;
}
.lf__ops {
  display: flex;
  gap: 2px;
}
.lf__actions {
  display: flex;
  justify-content: space-between;
  margin-top: var(--sp-3);
}
@media (max-width: 900px) {
  .lf {
    grid-template-columns: 1fr;
  }
  .lf__row {
    grid-template-columns: 1fr;
    padding-bottom: var(--sp-2);
    border-bottom: 1px dashed var(--c-border);
  }
}
</style>
