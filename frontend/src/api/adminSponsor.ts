/**
 * Admin sponsor-lookup management API (v1.9 需求七.2).
 *
 * 对照表增删查、CSV 批量导入。凭据明文只在录入请求体里出现，列表只回
 * 哈希前 8 位。
 */
import { adminDelete, adminGet, adminPost, adminUpload } from "./adminClient";

export interface SponsorEntryRow {
  id: string;
  credential_type: string;
  credential_hash_prefix: string;
  code_id: string | null;
  code_prefix: string | null;
  status: string;
  source_note: string | null;
  created_at: string | null;
}
export interface SponsorEntryPage {
  items: SponsorEntryRow[];
  meta: { page: number; size: number; total: number; pages: number };
}

export function listSponsorEntries(page = 1, size = 20, status = ""): Promise<SponsorEntryPage> {
  const params: Record<string, unknown> = { page, size };
  if (status) params.status = status;
  return adminGet<SponsorEntryPage>("/admin/sponsor-lookup", params);
}

export function createSponsorEntry(payload: {
  credential_type: string;
  credential: string;
  code?: string;
  source_note?: string;
}): Promise<{ id: string; status: string }> {
  return adminPost<{ id: string; status: string }>("/admin/sponsor-lookup", payload);
}

export function deleteSponsorEntry(id: string): Promise<{ id: string; deleted: boolean }> {
  return adminDelete<{ id: string; deleted: boolean }>(`/admin/sponsor-lookup/${id}`);
}

export function importSponsorCsv(file: File): Promise<{ imported: number; skipped: number; errors: string[] }> {
  const form = new FormData();
  form.append("file", file);
  return adminUpload<{ imported: number; skipped: number; errors: string[] }>(
    "/admin/sponsor-lookup/import",
    form,
  );
}
