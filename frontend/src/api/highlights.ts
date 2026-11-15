/**
 * 画线与批注的接口封装（I1–I6）。
 *
 * 单独一个模块而不是塞进 `content.ts`：画线是**用户态**数据，content 是全站
 * 共享的内容面。两者的隔离规则不同（画线双键过滤、越权 403），放在一起容易
 * 让后来者误用 content 的无用户过滤写法。
 *
 * 所有函数都走统一的 `apiGet/apiPost/...`，因此错误一律是 `ApiError`，
 * store 只需处理一种形状。
 */
import { BASE_URL, apiDelete, apiGet, apiPatch, apiPost } from "@/api/client";
import type {
  AnnotationCounts,
  HighlightCreatePayload,
  HighlightItem,
  HighlightListResult,
  ResolutionReport,
} from "@/api/types";

/**
 * 新建一条画线（I1 高亮/加批注，I5 整段收藏）。
 *
 * @param slug 书的 slug；space_id 由服务端从它解析，前端不传（H1）。
 * @param nodeId 锚点所属文档。
 * @param payload 锚点四要素与批注。
 * @returns 落库后的完整条目，用来把乐观项换成真实 id。
 */
export function create(
  slug: string,
  nodeId: string,
  payload: HighlightCreatePayload,
): Promise<HighlightItem> {
  return apiPost<HighlightItem>(
    `/highlights/spaces/${encodeURIComponent(slug)}/nodes/${encodeURIComponent(nodeId)}`,
    payload as unknown as Record<string, unknown>,
  );
}

/**
 * 画线栏列表（I4）。
 *
 * @param params 筛选条件；`book` 是 slug 而不是 space_id。
 * @returns 扁平列表与总数，两级分组在前端做。
 */
export function list(params: {
  book?: string;
  q?: string;
  status?: "active" | "mismatch";
  limit?: number;
  offset?: number;
}): Promise<HighlightListResult> {
  return apiGet<HighlightListResult>("/highlights", params);
}

/**
 * 改一条画线的批注（I1）。
 *
 * @param id 目标行。
 * @param annotation 新批注；空串表示清空。
 * @returns 更新后的 id 与批注。
 */
export function patch(
  id: string,
  annotation: string | null,
): Promise<{ id: string; annotation: string | null }> {
  return apiPatch<{ id: string; annotation: string | null }>(
    `/highlights/${encodeURIComponent(id)}`,
    { annotation },
  );
}

/**
 * 删一条画线。
 *
 * @param id 目标行。
 * @returns 删除行数。
 */
export function remove(id: string): Promise<{ removed: number }> {
  return apiDelete<{ removed: number }>(`/highlights/${encodeURIComponent(id)}`);
}

/**
 * 批量删除勾选的画线（I4）。
 *
 * 用 POST 而不是 DELETE：DELETE 带请求体在部分代理与浏览器实现里会被丢弃，
 * 而这是一次带 id 列表的批量操作，不能靠查询串塞下几百个 UUID。
 *
 * @param ids 勾选的行 id。
 * @returns 删除行数。
 */
export function bulkDelete(ids: string[]): Promise<{ removed: number }> {
  return apiPost<{ removed: number }>("/highlights/bulk-delete", { ids });
}

/**
 * 上报回找结果（I2）。前端持有渲染后的真实文本，是权威判定方。
 *
 * @param report 一批 `{id, status}`。
 * @returns 实际变化行数。
 */
export function resolve(report: ResolutionReport): Promise<{ changed: number }> {
  return apiPost<{ changed: number }>(
    "/highlights/resolve",
    report as unknown as Record<string, unknown>,
  );
}

/**
 * 按文档取带批注的条数（I1 红点旁的徽标）。
 *
 * @param slug 书的 slug。
 * @returns `{node_id: 条数}`。
 */
export function counts(slug: string): Promise<AnnotationCounts> {
  return apiGet<AnnotationCounts>(
    `/highlights/spaces/${encodeURIComponent(slug)}/annotation-counts`,
  );
}

/**
 * 拼出导出 URL（I4）。
 *
 * 只返回 URL 不发请求：导出要让**浏览器**去下载（`<a download>`），
 * 用 axios 拉成 blob 会把整份文件读进内存，正好破坏 J1 的流式约束。
 *
 * @param params 筛选条件与勾选 id。
 * @returns 相对 API base 的下载地址。
 */
export function exportUrl(params: {
  book?: string;
  q?: string;
  ids?: string[];
}): string {
  const query = new URLSearchParams();
  if (params.book) query.set("book", params.book);
  if (params.q) query.set("q", params.q);
  if (params.ids?.length) query.set("ids", params.ids.join(","));
  const suffix = query.toString();
  // 必须带 BASE_URL：这是交给浏览器的绝对下载地址，不经过 axios 实例，
  // 少了前缀会打到前端路由上，用户下到一个 HTML 而不是 txt。
  return `${BASE_URL}/highlights/export${suffix ? `?${suffix}` : ""}`;
}