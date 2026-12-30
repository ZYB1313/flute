<script setup lang="ts">
/**
 * v4.5.0 我的掌握度：不光看做没做对，还看是怎么写出来的。
 *
 * 一步写对了，但动笔前想了很久、写写停停、擦了又写，说明还不熟；这里把最近的作答按
 * 知识点（题目出自哪一页）和步骤类型汇总成三档：熟练 / 会但不稳 / 还没掌握。
 * 没有数据时不显示（不猜）。失败静默：这只是参考信息。
 */
import { onMounted, ref, watch } from "vue";

import { fetchSolveMastery, type SolveMastery, type SolveMasteryRow } from "@/api/solve";

const props = defineProps<{ space?: string | null }>();

const data = ref<SolveMastery | null>(null);

async function load(): Promise<void> {
  try {
    data.value = await fetchSolveMastery(props.space ?? undefined);
  } catch {
    data.value = null;
  }
}

onMounted(load);
watch(() => props.space, load);

function rows(list: SolveMasteryRow[]): SolveMasteryRow[] {
  return list.slice(0, 5);
}
</script>

<template>
  <section v-if="data && data.evidence > 0" class="mastery" aria-label="我的掌握度" data-test="solve-mastery">
    <h2 class="mastery__title">我的掌握度</h2>
    <p class="mastery__desc">
      按最近的作答估计：写对没有、有没有看提示，还有写的时候停了多久、擦改了几次。写对但很吃力的，不算熟练。
    </p>
    <div class="mastery__cols">
      <div v-if="data.topics.length" class="mastery__col">
        <h3>知识点</h3>
        <ul>
          <li v-for="row in rows(data.topics)" :key="row.name" :class="`mastery__row--${row.level}`">
            <span class="mastery__name">{{ row.name }}</span>
            <span class="mastery__bar" aria-hidden="true"><i :style="{ width: `${Math.round(row.score * 100)}%` }" /></span>
            <span class="mastery__level">{{ row.level_label }}</span>
          </li>
        </ul>
      </div>
      <div v-if="data.skills.length" class="mastery__col">
        <h3>步骤类型</h3>
        <ul>
          <li v-for="row in rows(data.skills)" :key="row.name" :class="`mastery__row--${row.level}`">
            <span class="mastery__name">{{ row.name }}</span>
            <span class="mastery__bar" aria-hidden="true"><i :style="{ width: `${Math.round(row.score * 100)}%` }" /></span>
            <span class="mastery__level">{{ row.level_label }}</span>
          </li>
        </ul>
      </div>
    </div>
    <p v-if="Object.keys(data.fluency).length" class="mastery__fluency" data-test="solve-mastery-fluency">
      书写过程：<template v-for="(count, label) in data.fluency" :key="label">{{ label }} {{ count }} 步　</template>
    </p>
  </section>
</template>

<style scoped>
.mastery {
  display: flex;
  flex-direction: column;
  gap: var(--sp-2);
  padding: var(--sp-4);
  border: 1px solid var(--nm-edge, var(--c-border));
  border-radius: 16px;
  background: var(--c-bg-elev);
}

.mastery__title {
  margin: 0;
  font-size: var(--fs-md);
}

.mastery__desc,
.mastery__fluency {
  margin: 0;
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
}

.mastery__cols {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: var(--sp-3);
}

.mastery__col h3 {
  margin: 0 0 6px;
  font-size: var(--fs-sm);
}

.mastery__col ul {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.mastery__col li {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 72px 5.5em;
  align-items: center;
  gap: var(--sp-2);
  font-size: var(--fs-sm);
}

.mastery__name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.mastery__bar {
  height: 6px;
  border-radius: 999px;
  background: var(--c-bg-sunken);
  overflow: hidden;
}

.mastery__bar i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--c-accent);
}

.mastery__row--shaky .mastery__bar i {
  background: var(--c-warning, #d69e2e);
}

.mastery__row--weak .mastery__bar i {
  background: var(--c-danger, #e53e3e);
}

.mastery__level {
  font-size: var(--fs-xs);
  color: var(--c-text-muted);
  text-align: right;
}
</style>
