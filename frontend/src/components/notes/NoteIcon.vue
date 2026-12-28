<script setup lang="ts">
/** 笔记页共用的线性图标，颜色跟随文字。 */
defineProps<{ name: keyof typeof PATHS }>();
</script>

<script lang="ts">
const PATHS = {
  back: "M15 5l-7 7 7 7",
  formula: "M17 5H7l6 7-6 7h10",
  ink: "M4 20l1-4L16 5l3 3L8 19l-4 1zM13.5 7.5l3 3",
  heading: "M6 5v14M18 5v14M6 12h12",
  bold: "M7 5h6a3.5 3.5 0 010 7H7zM7 12h7a3.5 3.5 0 010 7H7z",
  list: "M9 6h11M9 12h11M9 18h11M4.5 6h.01M4.5 12h.01M4.5 18h.01",
  number: "M10 6h10M10 12h10M10 18h10M4 5l1.5-1v5M4 14.5h2.5L4 18h2.5",
  todo: "M4 6l1.5 1.5L8 5M4 13l1.5 1.5L8 12M12 6.5h8M12 13.5h8M4 20h4M12 20h8",
  quote: "M5 5v14M10 8h9M10 12h9M10 16h6",
  image: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15.5 9h.01",
  focus: "M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5",
  panel: "M4 5h16v14H4zM14.5 5v14",
  ask: "M5 5h14v11h-8l-4 4v-4H5zM9 10.5h.01M12 10.5h.01M15 10.5h.01",
  move: "M3 7h6l2 2h10v10H3zM10 14h6M13.5 11.5L16 14l-2.5 2.5",
  trash: "M5 7h14M10 7V4h4v3M7 7l1 13h8l1-13M10.5 11v5M13.5 11v5",
  plus: "M12 5v14M5 12h14",
  folder: "M3 6h6l2 2h10v11H3zM12 11v5M9.5 13.5h5",
  book: "M5 4h12a2 2 0 012 2v14H7a2 2 0 01-2-2zM5 18a2 2 0 012-2h12",
  search: "M10.5 4a6.5 6.5 0 110 13 6.5 6.5 0 010-13zM15.5 15.5L20 20",
  close: "M6 6l12 12M18 6L6 18",
  tidy: "M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 16v4M17 18h4",
  rewrite: "M4 7h16M4 12h10M4 17h7M17 13v7M14 17l3 3 3-3",
  explain: "M9 18h6M10 21h4M8.5 15a6 6 0 117 0c-.6.5-.9 1-.9 1.5h-5.2c0-.5-.3-1-.9-1.5z",
  place: "M4 6h16M4 18h16M4 12h5M15 12h5M12 9v6M10 13l2 2 2-2",
  history: "M4 12a8 8 0 102.3-5.6M4 4v4h4M12 8v4l3 2",
} as const;
</script>

<template>
  <svg class="note-icon" viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path :d="PATHS[name]" />
  </svg>
</template>
