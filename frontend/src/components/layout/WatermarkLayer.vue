<script setup lang="ts">
/**
 * Forensic watermark layer (anti-theft, web tier).
 *
 * Tiles the signed-in user's email across the viewport at low opacity so a
 * photograph or screenshot of the screen is traceable to one account. This is
 * deterrence and attribution only: nothing in a browser can prevent a user from
 * capturing their own screen, and this component makes no claim otherwise.
 *
 * Two implementation details matter:
 *
 * * The email is XML-escaped AND URI-encoded. Escaping keeps the generated SVG
 *   well-formed if an address contains `&`; encoding is what makes injecting
 *   markup through an address impossible.
 * * `pointer-events: none` plus a very high z-index: it must sit above content
 *   without stealing a single click from the document underneath.
 */
import { computed } from "vue";

import { useAuthStore } from "@/stores/auth";

const auth = useAuthStore();

/** Opt out only by explicitly setting the flag to "false" (fail closed). */
const enabled = (import.meta.env.VITE_WATERMARK_ENABLED ?? "true") !== "false";

function escapeXml(value: string): string {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&apos;");
}

const backgroundStyle = computed(() => {
  if (!enabled) {
    return {};
  }
  const email = auth.user?.email ?? "";
  if (!email) {
    return {};
  }
  const svg =
    `<svg xmlns="http://www.w3.org/2000/svg" width="340" height="210">` +
    `<text x="170" y="105" fill="rgba(120,130,145,0.13)" font-size="14" ` +
    `font-family="sans-serif" text-anchor="middle" ` +
    `transform="rotate(-24 170 105)">${escapeXml(email)}</text></svg>`;
  return {
    backgroundImage: `url("data:image/svg+xml,${encodeURIComponent(svg)}")`,
  };
});
</script>

<template>
  <div v-if="enabled && auth.user" class="watermark" :style="backgroundStyle" aria-hidden="true" />
</template>

<style scoped>
.watermark {
  position: fixed;
  inset: 0;
  z-index: var(--z-watermark);
  pointer-events: none;
  background-repeat: repeat;
  /* Without this, Chromium drops background images when printing and the
     watermark would vanish from exactly the output it exists to mark. */
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}
</style>
