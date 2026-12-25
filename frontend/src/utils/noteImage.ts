/** 笔记图片：上传前缩小，插进正文时写成 Markdown。 */

const LONG_SIDE = 1600;
/** 已经够小的截图不重新压缩，文字边缘更清楚。 */
const SMALL_BYTES = 400 * 1024;

/** 粘贴或拖进来的东西里的图片。 */
export function imagesIn(data: DataTransfer | null): File[] {
  return [...(data?.files ?? [])].filter((f) => f.type.startsWith("image/"));
}

/**
 * 缩到长边 1600 以内再传：手机照片动辄几 MB，流量和服务器磁盘都省下来，
 * 重新编码还会去掉照片里的拍摄地点。动图和浏览器解不开的格式原样返回，由后端判断。
 */
export async function shrinkImage(file: File): Promise<Blob> {
  if (file.type === "image/gif" || typeof createImageBitmap !== "function") return file;
  let bitmap: ImageBitmap;
  try {
    bitmap = await createImageBitmap(file);
  } catch {
    return file;
  }
  try {
    const scale = Math.min(1, LONG_SIDE / Math.max(bitmap.width, bitmap.height));
    if (scale === 1 && file.size <= SMALL_BYTES && file.type !== "image/jpeg") return file;
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bitmap.width * scale);
    canvas.height = Math.round(bitmap.height * scale);
    const pen = canvas.getContext("2d");
    if (!pen) return file;
    // JPEG 没有透明层，透明处要先铺白，否则变黑。
    pen.fillStyle = "#fff";
    pen.fillRect(0, 0, canvas.width, canvas.height);
    pen.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const out = await new Promise<Blob | null>((done) => canvas.toBlob(done, "image/jpeg", 0.86));
    return out ?? file;
  } finally {
    bitmap.close();
  }
}

/** 图片单独成段，前后按需要补空行。 */
export function imageMarkdown(paths: string[], before = "", after = ""): string {
  const gap = (text: string, edge: RegExp): string => (!text || edge.test(text) ? "" : "\n\n");
  return `${gap(before, /\n\s*\n$/)}${paths.map((p) => `![图片](${p})`).join("\n\n")}${gap(after, /^\s*\n\s*\n/)}`;
}
