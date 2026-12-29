<script setup lang="ts">
import { computed, ref, useId, watch } from "vue";

import type { ComparisonSpec } from "@/api/charts";

const props = defineProps<{ spec: ComparisonSpec; mini?: boolean }>();

/** Column the learner has pinned for reading; `null` means the whole table. */
const selected = ref<number | null>(null);
/** Mini previews never show a highlighted column, even after a resize. */
const active = computed(() => (props.mini ? null : selected.value));

const columns = computed(() => props.spec.columns ?? []);
const columnCount = computed(() => columns.value.length);
const columnClass = computed(() => `ct--cols-${columnCount.value}`);

/** Keep every body row aligned to the header, even if the payload is ragged. */
const gridRows = computed(() =>
  (props.spec.rows ?? []).map((row, rowIndex) => ({
    key: rowIndex,
    label: row.label ?? "",
    cells: Array.from(
      { length: columnCount.value },
      (_, cellIndex) => row.cells?.[cellIndex] ?? "",
    ),
  })),
);

const hintId = `ct-hint-${useId().replace(/[^a-zA-Z0-9_-]/g, "")}`;

watch(
  () => props.spec,
  () => {
    selected.value = null;
  },
);

watch(
  () => props.mini,
  (isMini) => {
    if (isMini) selected.value = null;
  },
);

function columnName(index: number): string {
  return columns.value[index] || `对象 ${index + 1}`;
}

function toggleColumn(index: number): void {
  if (props.mini) return;
  selected.value = selected.value === index ? null : index;
}

const hint = computed(() => {
  if (active.value === null) {
    return "点击表头，聚焦一个对象并高亮整列；再点一次取消。";
  }
  return `正在聚焦「${columnName(active.value)}」，整列已高亮；再次点击该表头即可取消。`;
});

const tableLabel = computed(() => {
  const title = props.spec.title?.trim();
  return `${title || "对比"}：对比表${props.mini ? "缩略图" : ""}`;
});
</script>

<template>
  <div class="ct" :class="[{ 'ct--mini': mini }, columnClass]">
    <div class="ct__frame">
      <table class="ct__table" :aria-label="tableLabel">
        <thead>
          <tr>
            <th scope="col" class="ct__corner">
              <span v-if="!mini" class="ct__corner-text">对比维度</span>
              <span v-else class="ct__sr">对比维度</span>
            </th>
            <th
              v-for="n in columnCount"
              :key="n"
              scope="col"
              class="ct__head ct__col"
              :class="{ 'is-focused': active === n - 1 }"
            >
              <button
                v-if="!mini"
                type="button"
                class="ct__pick"
                :aria-pressed="selected === n - 1"
                :aria-describedby="hintId"
                @click="toggleColumn(n - 1)"
              >
                <span class="ct__pick-text">{{ columnName(n - 1) }}</span>
                <span class="ct__mark" aria-hidden="true"></span>
              </button>
              <span v-else class="ct__pick-text">{{ columnName(n - 1) }}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in gridRows" :key="row.key" class="ct__row">
            <th scope="row" class="ct__label">{{ row.label }}</th>
            <td
              v-for="(cell, ci) in row.cells"
              :key="ci"
              class="ct__cell ct__col"
              :class="{ 'is-focused': active === ci }"
            >
              {{ cell }}
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p
      v-if="!mini"
      :id="hintId"
      class="ct__hint"
      :class="{ 'is-active': active !== null }"
      aria-live="polite"
      aria-atomic="true"
    >
      {{ hint }}
    </p>
  </div>
</template>

<style scoped>
.ct {
  --ct-label-w: 26%;
  box-sizing: border-box;
  width: 100%;
  min-width: 0;
  container-type: inline-size;
}

.ct *,
.ct *::before,
.ct *::after {
  box-sizing: border-box;
}

.ct--cols-2 {
  --ct-label-w: 27%;
}

.ct--cols-3 {
  --ct-label-w: 24%;
}

.ct--cols-4 {
  --ct-label-w: 22%;
}

/* ---------- full table ---------- */

.ct__frame {
  width: 100%;
  overflow: hidden;
  border: 1px solid var(--nm-edge);
  border-radius: var(--r-lg);
  background: var(--c-bg-elev);
  box-shadow: var(--nm-raised);
}

.ct__table {
  width: 100%;
  table-layout: fixed;
  border-collapse: separate;
  border-spacing: 0;
}

.ct__sr {
  position: absolute;
  width: 1px;
  height: 1px;
  margin: -1px;
  padding: 0;
  overflow: hidden;
  clip: rect(0 0 0 0);
  clip-path: inset(50%);
  white-space: nowrap;
  border: 0;
}

.ct__corner,
.ct__label {
  width: var(--ct-label-w);
  text-align: left;
  vertical-align: top;
}

.ct__corner {
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-bg-sunken) 70%, var(--c-bg-elev));
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  font-weight: 600;
  line-height: 1.5;
  letter-spacing: 0.02em;
  overflow-wrap: anywhere;
}

.ct__head {
  padding: 0;
  border-bottom: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-bg-sunken) 70%, var(--c-bg-elev));
  vertical-align: top;
  transition: background-color var(--t-fast);
}

.ct__head + .ct__head,
.ct__cell {
  border-left: 1px solid var(--c-border);
}

.ct__pick {
  display: flex;
  align-items: flex-start;
  gap: var(--sp-2);
  width: 100%;
  height: 100%;
  margin: 0;
  padding: var(--sp-2) var(--sp-3);
  border: 0;
  border-radius: 0;
  background: transparent;
  color: var(--c-text);
  font: inherit;
  font-size: var(--fs-sm);
  font-weight: 680;
  line-height: 1.5;
  text-align: left;
  cursor: pointer;
  transition:
    background-color var(--t-fast),
    color var(--t-fast);
}

.ct__pick-text {
  flex: 1 1 auto;
  min-width: 0;
  overflow-wrap: anywhere;
}

/* Decorative state dot; it is hidden on narrow containers to save text width. */
.ct__mark {
  position: relative;
  flex: none;
  width: 16px;
  height: 16px;
  margin-top: 2px;
  border: 1.5px solid var(--c-border-strong);
  border-radius: 50%;
  background: transparent;
  transition:
    border-color var(--t-fast),
    background-color var(--t-fast);
}

.ct__pick:hover {
  background: color-mix(in srgb, var(--c-accent) 10%, transparent);
  color: var(--c-accent-hover);
}

.ct__pick:hover .ct__mark {
  border-color: var(--c-accent);
}

.ct__pick:focus-visible {
  outline: 2px solid var(--c-accent);
  outline-offset: -3px;
}

.ct__head.is-focused {
  border-left-color: color-mix(in srgb, var(--c-accent) 30%, var(--c-border));
  background: var(--c-accent-soft);
  box-shadow: inset 0 2px 0 var(--c-accent);
}

.ct__head.is-focused .ct__pick {
  color: var(--c-accent-hover);
}

.ct__head.is-focused .ct__mark {
  border-color: var(--c-accent);
  background: var(--c-accent);
}

.ct__head.is-focused .ct__mark::after {
  content: "";
  position: absolute;
  left: 4px;
  top: 1px;
  width: 5px;
  height: 9px;
  border: solid var(--c-text-inverse);
  border-width: 0 2px 2px 0;
  transform: rotate(42deg);
}

.ct__label {
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-bg-sunken) 42%, var(--c-bg-elev));
  color: var(--c-text);
  font-size: var(--fs-sm);
  font-weight: 650;
  line-height: 1.55;
  overflow-wrap: anywhere;
  white-space: pre-line;
}

.ct__cell {
  padding: var(--sp-2) var(--sp-3);
  border-bottom: 1px solid var(--c-border);
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-size: var(--fs-sm);
  font-weight: 400;
  line-height: 1.68;
  vertical-align: top;
  white-space: pre-line;
  overflow-wrap: anywhere;
  transition: background-color var(--t-fast);
}

.ct__row:last-child .ct__label,
.ct__row:last-child .ct__cell {
  border-bottom: 0;
}

.ct__cell.is-focused {
  border-left-color: color-mix(in srgb, var(--c-accent) 30%, var(--c-border));
  background: var(--c-accent-soft);
}

.ct__hint {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  margin: var(--sp-2) 2px 0;
  color: var(--c-text-muted);
  font-size: var(--fs-xs);
  line-height: 1.55;
  overflow-wrap: anywhere;
}

.ct__hint::before {
  content: "";
  flex: none;
  width: 6px;
  height: 6px;
  margin-top: 0.55em;
  border-radius: 50%;
  background: var(--c-text-faint);
  transition:
    background-color var(--t-fast),
    box-shadow var(--t-fast);
}

.ct__hint.is-active {
  color: var(--c-text);
}

.ct__hint.is-active::before {
  background: var(--c-accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--c-accent) 20%, transparent);
}

/* ---------- container-driven density: 420px rail and narrower ---------- */

@container (max-width: 470px) {
  .ct__corner {
    padding: var(--sp-2) 10px;
  }

  .ct__pick {
    gap: 6px;
    padding: 9px 10px;
  }

  .ct__label,
  .ct__cell {
    padding: 9px 10px;
  }
}

@container (max-width: 440px) {
  .ct__mark {
    display: none;
  }
}

@container (max-width: 420px) {
  .ct--cols-2 {
    --ct-label-w: 25%;
  }

  .ct--cols-3 {
    --ct-label-w: 22%;
  }

  .ct--cols-4 {
    --ct-label-w: 20%;
  }

  .ct__corner {
    padding: var(--sp-2);
  }

  .ct__pick {
    gap: 4px;
    padding: var(--sp-2);
  }

  .ct__label,
  .ct__cell {
    padding: var(--sp-2);
  }

  .ct__label {
    font-weight: 620;
  }
}

@container (max-width: 360px) {
  .ct--cols-2 {
    --ct-label-w: 24%;
  }

  .ct--cols-3 {
    --ct-label-w: 21%;
  }

  .ct__corner,
  .ct__pick,
  .ct__label,
  .ct__cell {
    padding-inline: 6px;
  }

  .ct__pick,
  .ct__label,
  .ct__cell {
    font-size: var(--fs-xs);
  }
}

/* ---------- mini preview: read-only, fits a 160px-tall thumbnail ---------- */

.ct--mini {
  user-select: none;
  pointer-events: none;
}

.ct--mini .ct__frame {
  border-radius: var(--r-md);
}

/* 7 rows + the header stay under ~120px so a 160px-tall thumbnail never clips. */
.ct--mini .ct__corner,
.ct--mini .ct__head {
  padding: 2px 6px;
  border-bottom: 1px solid var(--c-border);
  background: color-mix(in srgb, var(--c-bg-sunken) 78%, var(--c-bg-elev));
  color: var(--c-text);
  font-size: calc(var(--fs-xs) - 1px);
  font-weight: 680;
  line-height: 1.2;
  text-align: left;
  vertical-align: middle;
}

.ct--mini .ct__head + .ct__head {
  border-left: 1px solid var(--c-border);
}

.ct--mini .ct__pick-text {
  display: block;
  min-width: 0;
  overflow: hidden;
  font-weight: inherit;
  line-height: inherit;
  white-space: nowrap;
  text-overflow: ellipsis;
  overflow-wrap: normal;
}

/* Thumbnails are a single-line overview; the full view above never clips. */
.ct--mini .ct__label,
.ct--mini .ct__cell {
  padding: 0 6px;
  border-bottom: 1px solid var(--c-border);
  font-size: calc(var(--fs-xs) - 1px);
  line-height: 1.2;
  vertical-align: middle;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  overflow-wrap: normal;
}

.ct--mini .ct__label {
  background: color-mix(in srgb, var(--c-bg-sunken) 46%, var(--c-bg-elev));
  color: var(--c-text-muted);
  font-weight: 650;
}

.ct--mini .ct__cell {
  background: var(--c-bg-elev);
  color: var(--c-text);
  font-weight: 450;
}

.ct--mini .ct__row:last-child .ct__label,
.ct--mini .ct__row:last-child .ct__cell {
  border-bottom: 0;
}

@media (prefers-reduced-motion: reduce) {
  .ct__head,
  .ct__pick,
  .ct__mark,
  .ct__cell,
  .ct__hint::before {
    transition: none;
  }
}
</style>
