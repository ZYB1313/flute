/**
 * Public site configuration — the unauthenticated half of the reader app.
 *
 * Holds what the login/register pages render before anyone signs in: the site
 * name, the notice board, and the afdian "buy a code" entry point. It talks to
 * `/site/*` through the reader's `http` instance, so these requests go out with
 * no Authorization header at all — an anonymous page must look anonymous on the
 * wire, and must not accidentally carry a stored admin token.
 *
 * Cached in a store rather than fetched per-component because the login page and
 * (later) the header both want the site name, and the board is polled after a
 * purchase: one fetch, many readers.
 */

import { defineStore } from "pinia";
import { ref } from "vue";

import { getSiteConfig } from "@/api/siteApi";
import type { NoticeBoard, PublicSiteConfig } from "@/api/adminTypes";

export const useSiteStore = defineStore("site", () => {
  /** The public projection, or null until the first successful load. */
  const config = ref<PublicSiteConfig | null>(null);
  /** True between the fetch starting and settling. */
  const loading = ref(false);
  /** Last load failure message, for a non-fatal inline notice. */
  const error = ref<string | null>(null);

  /** An always-present board so templates need no null guards. */
  const noticeBoard = ref<NoticeBoard>({
    enabled: false,
    title: "",
    body: "",
    link_url: "",
    link_text: "",
  });

  /**
   * Load (or reload) the public config.
   *
   * Args:
   *   force: re-fetch even if a config is already cached. Used after a purchase
   *     so the board reflects a just-published edit.
   *
   * Never throws: a config the page cannot load degrades to the built-in
   * defaults rather than blocking sign-in.
   */
  async function load(force = false): Promise<void> {
    if (config.value && !force) {
      return;
    }
    loading.value = true;
    error.value = null;
    try {
      const payload = await getSiteConfig();
      config.value = payload;
      if (payload.notice_board) {
        noticeBoard.value = payload.notice_board;
      }
    } catch (err) {
      error.value = err instanceof Error ? err.message : "站点配置加载失败";
    } finally {
      loading.value = false;
    }
  }

  return { config, loading, error, noticeBoard, load };
});
