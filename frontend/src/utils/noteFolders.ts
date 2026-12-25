/** 笔记文件夹：由平铺的列表推出层级。 */
export interface NoteFolder {
  id: string;
  name: string;
  parent_id: string | null;
}

/** 从最外层到这个文件夹的一串；不存在时为空。 */
export function trail(folders: NoteFolder[], id: string | null): NoteFolder[] {
  const out: NoteFolder[] = [];
  for (let at = id; at && out.length < 20; ) {
    const folder = folders.find((f) => f.id === at);
    if (!folder) break;
    out.unshift(folder);
    at = folder.parent_id;
  }
  return out;
}

export const pathOf = (folders: NoteFolder[], id: string | null): string =>
  ["我的笔记", ...trail(folders, id).map((f) => f.name)].join(" / ");

/** 可以移进去的位置；移动文件夹时去掉它自己和里面的。 */
export function places(folders: NoteFolder[], moving?: string): { id: string | null; label: string }[] {
  const ok = folders.filter((f) => !moving || !trail(folders, f.id).some((t) => t.id === moving));
  return [
    { id: null, label: "我的笔记（最外层）" },
    ...ok.map((f) => ({ id: f.id, label: trail(folders, f.id).map((t) => t.name).join(" / ") })),
  ];
}

/** 文件夹里一共几篇，含子文件夹。 */
export function countIn(folders: NoteFolder[], notes: { folder_id?: string | null }[], id: string): number {
  return notes.filter((n) => n.folder_id && trail(folders, n.folder_id).some((t) => t.id === id)).length;
}
