/** 回答用到的一篇笔记；quote 是原文摘录，用来在正文里定位。 */
export interface AiSource {
  node_id: string;
  title: string;
  quote: string;
}

export function readSources(raw: unknown): AiSource[] {
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (s): s is AiSource =>
      typeof s === "object" && s !== null &&
      ["node_id", "title", "quote"].every((k) => typeof (s as Record<string, unknown>)[k] === "string"),
  );
}
