<script setup lang="ts">
/** 这一步用到了学生自己前面算出 / 拟合出的值：明确写出来，学生才知道模型里是哪个数。 */
defineProps<{ items?: { key: string; label: string; unit: string; value: number }[] }>();

function fmt(v: number): string {
  return String(Number(v.toPrecision(4)));
}
</script>

<template>
  <p v-if="items?.length" class="carried" data-test="pbl-carried">
    用到你前面得出的：
    <span v-for="c in items" :key="c.key">{{ c.label }} = <strong>{{ fmt(c.value) }}</strong> {{ c.unit }}　</span>
  </p>
</template>

<style scoped>
.carried {
  margin: 0;
  padding: 6px 10px;
  border-radius: var(--r-sm);
  background: var(--co-answer-bg);
  font-size: var(--fs-sm);
}
</style>
