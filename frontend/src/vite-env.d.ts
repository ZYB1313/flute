/// <reference types="vite/client" />

/**
 * Build-time environment, injected by Vite from `VITE_*` variables.
 *
 * Every value arrives as a string or undefined -- Vite does no coercion -- so
 * booleans such as the watermark flag are compared against `"true"` at the use
 * site rather than here.
 */
interface ImportMetaEnv {
  /** API base, e.g. `/api/v1`. Relative, so dev proxy and nginx both work. */
  readonly VITE_API_BASE_URL?: string;
  /** Browser tab title. */
  readonly VITE_APP_TITLE?: string;
  /** `"true"` to render the forensic watermark layer. */
  readonly VITE_WATERMARK_ENABLED?: string;
  /** v4.0.1：构建时的提交号（前 7 位），本地开发为 `"dev"` 或未定义。 */
  readonly VITE_BUILD_SHA?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
