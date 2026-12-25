/** 我的笔记：编辑、关联与 AI 辅助（后端 /api/v1/notes）。 */
import type { AiSource } from "@/utils/sources";

import type { NoteFolder } from "@/utils/noteFolders";

import { errorFromResponse, fetchSseWithRefresh } from "./aiStream";
import { apiDelete, apiGet, apiPost, apiPut, BASE_URL, http, toApiError } from "./client";
import type { OkEnvelope } from "./types";

export type NoteAction = "organize" | "detail" | "explain";

export interface NoteListItem {
  id: string;
  title: string;
  /** 所在文件夹；空为最外层。 */
  folder_id?: string | null;
  excerpt: string;
  word_count: number;
  backlink_count: number;
  updated_at: string | null;
}

export interface NoteAiResult {
  id: string;
  action: NoteAction;
  action_label: string;
  level: number;
  level_label: string;
  source_text: string;
  content: string;
  sources: AiSource[];
  created_at: string | null;
}

export interface NoteDetail {
  id: string;
  slug: string;
  title: string;
  folder_id?: string | null;
  body: string;
  body_sha256: string;
  updated_at: string | null;
  /** 正文里的 [[链接]]；node_id 为空表示还没有这篇笔记。 */
  links: { title: string; node_id: string | null }[];
  backlinks: { node_id: string; title: string }[];
  /** 只有打开笔记时才带。 */
  ai_results?: NoteAiResult[];
  /** 正文里图片的可显示地址（路径 → 签名链接），打开笔记时带。 */
  images?: Record<string, string>;
}

export interface NoteVersion {
  id: string;
  created_at: string;
}

export interface NoteVersionBody extends NoteVersion {
  body: string;
  images: Record<string, string>;
}

export interface TrashedNote {
  id: string;
  title: string;
  excerpt: string;
  word_count: number;
  deleted_at: string | null;
}

export interface NoteHit {
  id: string;
  title: string;
  /** 命中处前后的一小段原文。 */
  snippet: string;
}

export interface LinkTarget {
  node_id: string;
  title: string;
  slug: string;
  space_name: string;
  own: boolean;
  reason: string;
  markup: string;
}

export type NoteAiEvent =
  | { type: "delta"; text: string }
  | { type: "queued"; position: number | null }
  | { type: "saved"; result: NoteAiResult }
  | { type: "error"; text: string };

const at = (id: string): string => `/notes/${encodeURIComponent(id)}`;

export const listNotes = (): Promise<{ slug: string | null; notes: NoteListItem[]; folders?: NoteFolder[] }> => apiGet("/notes");
export const createNote = (title: string, body = "", folder: string | null = null): Promise<NoteDetail> =>
  apiPost("/notes", { title, body, folder_id: folder });
export const moveNote = (id: string, folder: string | null): Promise<unknown> =>
  apiPut(`${at(id)}/folder`, { folder_id: folder });
export const createFolder = (name: string, parent: string | null): Promise<{ id: string }> =>
  apiPost("/notes/folders", { name, parent_id: parent });
export const updateFolder = (id: string, name: string, parent: string | null): Promise<unknown> =>
  apiPut(`/notes/folders/${encodeURIComponent(id)}`, { name, parent_id: parent });
export const deleteFolder = (id: string): Promise<unknown> => apiDelete(`/notes/folders/${encodeURIComponent(id)}`);
export const getNote = (id: string): Promise<NoteDetail> => apiGet(at(id));
export const saveNote = (id: string, title: string, body: string, base: string): Promise<NoteDetail> =>
  apiPut(at(id), { title, body, base_sha256: base });
export const deleteNote = (id: string): Promise<unknown> => apiDelete(at(id));
export const restoreNote = (id: string): Promise<NoteDetail> => apiPost(`${at(id)}/restore`);
export const searchNotes = (q: string): Promise<NoteHit[]> => apiGet("/notes/search", { q });
export const listTrash = (): Promise<TrashedNote[]> => apiGet("/notes/trash");
export const purgeNote = (id: string): Promise<unknown> => apiDelete(`/notes/trash/${encodeURIComponent(id)}`);
export const emptyTrash = (): Promise<unknown> => apiDelete("/notes/trash");
export const listNoteVersions = (id: string): Promise<NoteVersion[]> => apiGet(`${at(id)}/versions`);
export const getNoteVersion = (id: string, version: string): Promise<NoteVersionBody> =>
  apiGet(`${at(id)}/versions/${encodeURIComponent(version)}`);
export const restoreNoteVersion = (id: string, version: string, base: string): Promise<NoteDetail> =>
  apiPost(`${at(id)}/versions/${encodeURIComponent(version)}/restore`, { base_sha256: base });

/** 上传一张图片；不手动设 Content-Type，boundary 由浏览器带上。 */
export async function uploadNoteImage(image: Blob): Promise<{ path: string; url: string }> {
  const form = new FormData();
  form.append("file", image, "image");
  try {
    const res = await http.post<OkEnvelope<{ path: string; url: string }>>("/notes/images", form, { timeout: 120000 });
    return res.data.data!;
  } catch (err) {
    throw toApiError(err);
  }
}
export const findLinkTargets = (id: string, said = ""): Promise<LinkTarget[]> =>
  apiPost(`${at(id)}/link-targets`, { said });
export const deleteNoteResult = (id: string): Promise<unknown> => apiDelete(`/notes/ai/${encodeURIComponent(id)}`);

function parse(frame: string): NoteAiEvent | null {
  const data = frame.split("\n").filter((l) => l.startsWith("data:")).map((l) => l.slice(5)).join("\n");
  try {
    const value = JSON.parse(data) as NoteAiEvent;
    return ["delta", "queued", "saved", "error"].includes(value.type) ? value : null;
  } catch {
    return null;
  }
}

export async function* streamNoteAi(
  id: string,
  body: { action: NoteAction; text: string; level: number; context?: string; question?: string },
  signal?: AbortSignal,
): AsyncGenerator<NoteAiEvent> {
  const response = await fetchSseWithRefresh(`${BASE_URL}${at(id)}/ai`, {
    method: "POST",
    credentials: "include",
    signal,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok || !(response.headers.get("content-type") ?? "").includes("text/event-stream") || !response.body) {
    throw await errorFromResponse(response);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    for (;;) {
      const { done, value } = await reader.read();
      buffer += done ? `${decoder.decode()}\n\n` : decoder.decode(value, { stream: true });
      for (let cut = buffer.indexOf("\n\n"); cut !== -1; cut = buffer.indexOf("\n\n")) {
        const event = parse(buffer.slice(0, cut));
        buffer = buffer.slice(cut + 2);
        if (event) yield event;
      }
      if (done) return;
    }
  } finally {
    reader.releaseLock();
  }
}
