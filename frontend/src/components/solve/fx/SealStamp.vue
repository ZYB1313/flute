<script setup lang="ts">
/** 盖章：印章从高处落下，纸面一震，留下略有缺墨的印迹。 */
defineProps<{ text: string }>();
</script>

<template>
  <div class="seal" role="img" :aria-label="text" data-test="seal-stamp">
    <span class="seal__ink">{{ text }}</span>
  </div>
</template>

<style scoped>
.seal {
  display: inline-grid;
  place-items: center;
  flex: none;
  width: 84px;
  height: 84px;
  border: 3.5px solid var(--c-success);
  border-radius: 50%;
  outline: 1.5px solid var(--c-success);
  outline-offset: -9px;
  color: var(--c-success);
  transform: rotate(-13deg);
  opacity: 0.9;
  /* 缺墨：几处油墨没压实的浅斑。 */
  mask-image:
    radial-gradient(circle at 24% 30%, rgb(0 0 0 / 45%) 0 5%, transparent 9%),
    radial-gradient(circle at 74% 66%, rgb(0 0 0 / 40%) 0 7%, transparent 12%),
    linear-gradient(#000, #000);
  mask-composite: exclude;
  animation: seal-hit 380ms 260ms cubic-bezier(0.7, 0, 0.9, 0.5) both;
}

.seal__ink {
  font-family: "Kaiti SC", STKaiti, KaiTi, serif;
  font-size: 25px;
  font-weight: 700;
  letter-spacing: 2px;
}

@keyframes seal-hit {
  0% {
    opacity: 0;
    transform: rotate(-24deg) scale(2.6);
  }
  70% {
    opacity: 1;
    transform: rotate(-13deg) scale(0.93);
  }
  100% {
    opacity: 0.9;
    transform: rotate(-13deg) scale(1);
  }
}

@media (prefers-reduced-motion: reduce) {
  .seal {
    animation: none;
  }
}
</style>
