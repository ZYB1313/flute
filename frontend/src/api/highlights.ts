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
import { apiDelete, apiGet, apiPatch, apiPost } from "@/api/client";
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
 * 签发导出签名 URL（I4 / v1.8）。
 *
 * 导出要让**浏览器**去下载（`<a download>`），用 axios 拉成 blob 会把整份
 * 文件读进内存，正好破坏 J1 的流式约束。但浏览器直连带不了 Authorization
 * 头，裸 URL 只会 401「需要授权」——所以先用 axios（带头）签发一个短期
 * 单次签名 URL，再把它交给浏览器下载。
 *
 * @param params 筛选条件与勾选 id。
 * @returns 带签名参数、可被浏览器直接下载的地址。
 */
export async function signedExportUrl(params: {
  book?: string;
  q?: string;
  ids?: string[];
}): Promise<string> {
  const body: Record<string, unknown> = {};
  if (params.book) body.book = params.book;
  if (params.q) body.q = params.q;
  if (params.ids?.length) body.ids = params.ids;
  const out = await apiPost<{ url: string; expires_at: number }>("/highlights/export/sign", body);
  return out.url;
}