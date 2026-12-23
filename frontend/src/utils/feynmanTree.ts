/**
 * 费曼对话树的展示逻辑（v3.3.0）：把平铺的节点排成带层级的行，并统一状态文案。
 * 纯函数，无 DOM 依赖。
 */
import type { FeynmanNode, FeynmanTrack, FeynmanVerdict } from "@/api/feynman";

/** 一行：节点 + 缩进层级。 */
export interface TreeRow {
  node: FeynmanNode;
  depth: number;
}

/** 状态的视觉语气；颜色之外始终配文字，不靠颜色单独传达。 */
export type NodeTone = "good" | "half" | "bad" | "todo" | "now" | "fork";

/**
 * 深度优先排成行：主线按题序，分叉紧跟父节点、按出现先后。
 *
 * 父节点缺失或成环的脏数据按根处理，保证每个节点恰好出现一次。
 */
export function treeRows(nodes: FeynmanNode[]): TreeRow[] {
  const ids = new Set(nodes.map((n) => n.id));
  const children = new Map<string | null, FeynmanNode[]>();
  for (const node of nodes) {
    const key = node.parent_id !== null && ids.has(node.parent_id) ? node.parent_id : null;
    children.set(key, [...(children.get(key) ?? []), node]);
  }
  for (const list of children.values()) {
    list.sort((a, b) => a.ordinal - b.ordinal);
  }
  const rows: TreeRow[] = [];
  const seen = new Set<string>();
  const walk = (node: FeynmanNode, depth: number): void => {
    if (seen.has(node.id)) return;
    seen.add(node.id);
    rows.push({ node, depth });
    for (const child of children.get(node.id) ?? []) walk(child, depth + 1);
  };
  for (const root of children.get(null) ?? []) walk(root, 0);
  for (const node of nodes) walk(node, 0);
  return rows;
}

/** 从根到该节点的路径（含自身）。 */
export function pathTo(nodes: FeynmanNode[], id: string): FeynmanNode[] {
  const byId = new Map(nodes.map((n) => [n.id, n]));
  const path: FeynmanNode[] = [];
  let cursor = byId.get(id);
  while (cursor !== undefined && !path.includes(cursor)) {
    path.unshift(cursor);
    cursor = cursor.parent_id === null ? undefined : byId.get(cursor.parent_id);
  }
  return path;
}

export const VERDICT_LABELS: Record<FeynmanVerdict, string> = {
  correct: "已掌握",
  partial: "部分正确",
  wrong: "理解有误",
  vague: "含糊",
  unanswered: "没答上来",
};

const VERDICT_TONES: Record<FeynmanVerdict, NodeTone> = {
  correct: "good",
  partial: "half",
  vague: "half",
  wrong: "bad",
  unanswered: "bad",
};

/** 节点状态：文案 + 语气。 */
export function nodeState(node: FeynmanNode): { label: string; tone: NodeTone } {
  if (node.kind === "branch") {
    if (node.status === "resolved") return { label: "已弄懂", tone: "good" };
    return node.status === "learning"
      ? { label: "学习中", tone: "now" }
      : { label: "待弄懂", tone: "fork" };
  }
  if (node.verdict !== null) {
    return { label: VERDICT_LABELS[node.verdict], tone: VERDICT_TONES[node.verdict] };
  }
  if (node.status === "judged") return { label: "未判定", tone: "todo" };
  return node.status === "asked"
    ? { label: "等你回答", tone: "now" }
    : { label: "还没问到", tone: "todo" };
}

/** 改版前的轨迹转成同一种节点，只读展示用。 */
export function legacyNodes(track: FeynmanTrack): FeynmanNode[] {
  return (Array.isArray(track.tree) ? track.tree : []).map((n) => ({
    id: `${track.round_id}-${n.index}`,
    parent_id:
      n.is_followup && n.parent_index !== null ? `${track.round_id}-${n.parent_index}` : null,
    kind: "main",
    ordinal: n.index,
    concept: n.concept,
    chapter: track.chapter ?? "",
    status: "judged",
    verdict: n.verdict !== null && n.verdict in VERDICT_LABELS ? (n.verdict as FeynmanVerdict) : null,
    confused: false,
    by_user: false,
    gap: "",
    question: "",
    answer: "",
    feedback: "",
    messages: [],
  }));
}
