/**
 * Wire types, mirrored field-for-field from the backend Pydantic schemas.
 *
 * Kept hand-written rather than generated: the surface is small, and a
 * hand-maintained file that fails `vue-tsc` when the backend renames a field
 * is a louder signal than a generated file nobody reads. Every name below was
 * checked against `backend/app/schemas/{auth,content,common}.py`.
 *
 * Ids are strings because UUIDs cross the JSON boundary as text, and dates
 * are ISO-8601 strings -- the server never emits a `datetime` object.
 */

/** Success envelope: `{code, msg, data}`. `code === 0` means success. */
export interface OkEnvelope<T> {
  code: number;
  msg: string;
  data: T | null;
}

/** Failure envelope: `{code, msg, trace_id}`. Built by the error handler. */
export interface ErrorEnvelope {
  code: number;
  msg: string;
  trace_id: string;
  detail?: Record<string, unknown> | null;
}

/** Pagination metadata accompanying a paged result (G3). */
export interface PageMeta {
  page: number;
  size: number;
  total: number;
  pages: number;
}

// ---------------------------------------------------------------------------
// auth (A1-A4)
// ---------------------------------------------------------------------------

/**
 * Flows a verification code may be issued for. Kept apart server-side so a code
 * requested for one cannot complete another.
 *
 * `purchase` gates order creation: paying binds a licence to an address this
 * flow creates, and requiring a code sent there stops an attacker from draining
 * the activation-code pool with orders addressed to mailboxes they do not own.
 */
export type CodePurpose = "login" | "register" | "purchase" | "trial";

export interface SendCodeOut {
  sent: boolean;
  /** Seconds until another code may be requested (the 60s throttle). */
  resend_after: number;
  /** Populated ONLY in dev mail mode; always null in production. */
  dev_code: string | null;
}

export interface UserOut {
  id: string;
  email: string;
  role: "user" | "admin" | string;
  /** Effective entitlement state; drives the A6 expiry gate. */
  license_status: "none" | "active" | "expired" | "revoked" | string;
  license_expire_at: string | null;
  /**
   * 账号昵称（V2.1.2，绑定在服务端 users.username）。未设置为 null；
   * 可选是因为旧版本缓存的投影可能缺省——缺省视同未设置。
   */
  nickname?: string | null;
}

/**
 * What a login, register or refresh returns to the browser.
 *
 * This is a token pair MINUS the refresh token. The refresh token still exists
 * and is still rotated — it simply travels as an HttpOnly cookie on the response,
 * never in the body, so script on the page cannot read or exfiltrate it. The
 * access token is held in memory only (see `api/token.ts`).
 *
 * `expires_in` is the access-token lifetime in seconds; the client uses it to
 * schedule a silent refresh before expiry.
 */
export interface SessionOut {
  access_token: string;
  token_type: "bearer";
  /** Access-token lifetime in seconds, for client-side refresh scheduling. */
  expires_in: number;
  user: UserOut;
}

/**
 * Returned INSTEAD of a `SessionOut` when a correct password needs a second
 * factor. The caller branches on `status === "totp_required"`; the absence of an
 * access token is not the discriminator, because relying on a missing field is
 * how a refactor silently drops the second step.
 *
 * `enrolment_required` splits the two follow-up endpoints: false means the admin
 * HAS an authenticator and should post a code to `/auth/admin/login/totp`; true
 * means the deployment requires TOTP and this admin has none yet, so they must
 * bind one via `/auth/admin/login/enrol`. Sending the challenge to the wrong one
 * is refused server-side, so the flag drives the UI rather than merely hinting.
 */
export interface TotpChallengeOut {
  status: "totp_required";
  challenge: string;
  /** Seconds the challenge stays valid. */
  expires_in: number;
  enrolment_required: boolean;
}

/**
 * Admin login is three-state: a session, a challenge, or a challenge that first
 * demands enrolment. Modelled as a union so `vue-tsc` forces every call site to
 * handle the challenge rather than assuming `access_token` is always present.
 */
export type AdminLoginResult = SessionOut | TotpChallengeOut;

/** Type guard: does an admin-login result carry a session rather than a challenge? */
export function isSession(result: AdminLoginResult): result is SessionOut {
  return "access_token" in result;
}

/**
 * Provisioning data for binding an authenticator. The `secret` is returned ONCE,
 * here — it is stored encrypted server-side and no endpoint ever returns it
 * again, so dismissing this response means re-scanning.
 *
 * `qr_png` is an inline data URI rather than an image URL on purpose: the payload
 * contains the secret, and a URL would put it in access logs, proxy caches and
 * browser history.
 */
export interface AdminTotpEnrolOut {
  secret: string;
  provisioning_uri: string;
  qr_png: string;
}

/**
 * An admin's second-factor state, for the security settings pane.
 *
 * `recovery_codes_left` is a COUNT, never the codes: they exist only as digests
 * and cannot be recovered, so there is nothing to return even in principle. The
 * number lets the console warn an admin whose pool is nearly empty.
 */
export interface AdminTotpStatusOut {
  enabled: boolean;
  required: boolean;
  feature_enabled: boolean;
  pending: boolean;
  recovery_codes_left: number;
}

// ---------------------------------------------------------------------------
// content (B)
// ---------------------------------------------------------------------------

export type NodeKind = "md" | "base" | "folder" | "asset";
export type PublishStatus = "draft" | "published" | "hidden";
export type VisibleScope = "all" | "batch" | "users";

/** A tree entry or search row. Never carries the body (G3). */
export interface NodeOut {
  id: string;
  space_id: string;
  parent_id: string | null;
  path: string;
  title: string;
  kind: NodeKind;
  published_status: PublishStatus;
  visible_scope: VisibleScope;
  sort_order: number;
  /** Per-viewer: whether the signed-in user pinned this (B1). */
  is_starred: boolean;
  backlink_count: number;
  updated_at: string | null;
  /** Frontmatter / `.base` property bag (C3). */
  properties: Record<string, unknown>;
  /**
   * 1.2: for `kind === "asset"` only — a reusable signed URL the browser can put
   * straight into an `<img src>` (no Authorization header). Absent for other kinds
   * and on responses from an older server.
   */
  asset_url?: string | null;
}

/** A single document, with the markdown source (B2). */
export interface NodeDetail extends NodeOut {
  /** Markdown source. Rendered client-side and sanitised with DOMPurify. */
  body: string;
  /** Digest of `body`; the render-cache key (G9). */
  body_sha256: string;
  /** True when the stored body was cut at the 200KB ceiling (G3). */
  truncated: boolean;
  word_count: number;
  /**
   * Wikilink titles H3 refused because they resolve in ANOTHER space (H3).
   *
   * Rendered as plain text, not as a dead link: the document exists, just not in
   * this book, so the struck-through "missing document" styling would be wrong
   * and would invite someone to create a duplicate. Optional so a response from
   * an older server still type-checks; absent means "nothing refused".
   */
  cross_space_links?: string[];
}

/** One inbound reference to the current document (B4). */
export interface BacklinkOut {
  src_id: string;
  src_title: string;
  src_path: string;
  kind: "wikilink" | "embed" | "ref" | string;
}

/** A library the principal may browse (F2 gate 2). */
export interface SpaceOut {
  id: string;
  slug: string;
  name: string;
  description: string | null;
  visibility: "private" | "licensed" | "public" | string;
  node_count: number;
  /**
   * V2.0.0 T3：当前访问者是否拥有该库（服务端按 viewer 计算）。
   * 首页管理态只允许勾选 is_owner 为 true 的自建库。可选：旧载荷/测试
   * 种子不带该字段时按 false 处理。
   */
  is_owner?: boolean;
}

/** v4.7.0：一本已删除知识库留下的、本人的未归属数据。 */
export interface DetachedSpaceOut {
  id: string;
  name: string;
  deleted_at: string | null;
  /** 已被哪本新库自动认领（剩下的是那本库里对不上的部分）；null = 还没认领。 */
  matched_space: { id: string; slug: string; name: string } | null;
  counts: {
    highlights: number;
    learning: number;
    feynman: number;
    attempts: number;
    errors: number;
  };
  /** 最近的若干条未归属划线（原文、章节、批注）。 */
  highlights: {
    id: string;
    text: string;
    chapter: string;
    annotation: string | null;
    color: string;
  }[];
}

/** v4.7.0：手动指定后实际搬过去的数量。 */
export interface DetachedAssignResult {
  detached_id: string;
  name: string;
  space_id: string;
  claimed: boolean;
  highlights: number;
  highlights_mismatch: number;
  learning: number;
  feynman: number;
  attempts: number;
  errors: number;
  problems_moved: number;
  nodes_matched: Record<string, number>;
}

/** The tree route returns the space plus a FLAT node list (B1). */
export interface SpaceTree {
  space: SpaceOut;
  nodes: NodeOut[];
}

/** A tag with its usage count over the VISIBLE corpus (B5). */
export interface TagOut {
  name: string;
  slug: string;
  parent_name: string | null;
  /** Slash depth, for indentation without client-side parsing. */
  depth: number;
  node_count: number;
}

/**
 * One tag's note list (B5).
 *
 * `tag` is echoed by the server rather than reconstructed from the URL: the route
 * param arrives percent-decoded, so reading it back would be a second decoding
 * path that could disagree with what was actually queried.
 */
export interface TagNodesOut {
  tag: string;
  /** Visible, non-folder documents carrying the tag, in reading order. */
  nodes: NodeOut[];
}

/** One search match (B9). */
export interface SearchHit {
  id: string;
  title: string;
  path: string;
  kind: NodeKind;
  /** Escaped excerpt with matches wrapped in `<mark>`. Sanitise before use. */
  snippet: string;
  score: number;
  tags: string[];
}

/** A page of search results (B9 / G3). */
export interface SearchOut {
  items: SearchHit[];
  total: number;
  page: number;
  size: number;
  took_ms: number;
}

/** A graph vertex; `degree` sizes it (B6). Tags are never vertices (1.1). */
export interface GraphNode {
  id: string;
  title: string;
  kind: NodeKind;
  degree: number;
}

/** A graph edge. Dangling links are omitted server-side. */
export interface GraphEdge {
  source: string;
  target: string;
}

/** A whole graph payload (B6). */
export interface GraphOut {
  nodes: GraphNode[];
  edges: GraphEdge[];
}

/**
 * 一条画线（I1–I6）。
 *
 * `pending` 是**前端专有**字段，服务端不返回：乐观更新先造一条本地项上屏，
 * 后端确认后换成真实条目。把它放进同一个类型而不是另建一个「乐观项」类型，
 * 是为了让渲染层只处理一种形状 —— 两种形状会让每个用到画线的组件都要写分支。
 */
export interface HighlightItem {
  id: string;
  node_id: string;
  space_id: string;
  /** 所属书的 slug，画线栏按它做第一级分组。 */
  book_slug: string;
  book_name: string;
  /** 落库时固化的章节路径（I2），不随文档改名而变。 */
  chapter_path: string;
  anchor_text: string;
  context_before: string;
  context_after: string;
  highlighted_text: string;
  annotation: string | null;
  /** v1.6 需求6：荧光笔颜色；旧数据可能缺失，渲染层按 yellow 兜底。 */
  color?: HighlightColor;
  /** `mismatch` 是诚实态：标灰显示「原文已变动」，数据保留。 */
  status: "active" | "mismatch";
  created_at: string | null;
  /** 乐观项尚未被后端确认；true 时不参与上报与导出。 */
  pending?: boolean;
}

/** v1.6 需求6：荧光笔调色盘的六种颜色。 */
export type HighlightColor = "yellow" | "green" | "blue" | "pink" | "orange" | "purple";

/** 建画线的请求体（不含 space_id / node_id / chapter_path，见 H1 与 I2）。 */
export interface HighlightCreatePayload {
  anchor_text: string;
  context_before: string;
  context_after: string;
  highlighted_text: string;
  annotation?: string | null;
  color?: HighlightColor;
}

/** 画线栏列表响应。 */
export interface HighlightListResult {
  items: HighlightItem[];
  total: number;
}

/** 回找结果上报（I2）。 */
export interface ResolutionReport {
  results: { id: string; status: "active" | "mismatch" }[];
}

/** `{node_id: 带批注的条数}`，红点旁的徽标用（I1）。 */
export type AnnotationCounts = Record<string, number>;
