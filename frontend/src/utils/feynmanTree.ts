/**
 * 费曼对话树的确定性树形布局（v1.8）。
 *
 * 不用力导：主干纵排、追问枝按 parent_index 缩进横出，同输入必得同布局，
 * 保证快照回溯后树形不漂移。纯函数，无 DOM 依赖，几何由单测钉死。
 */
import type { TreeNodeData } from "@/api/feynman";

/** 节点可附带的问答上下文（快照回溯/悬停提示用）。 */
export interface FeynmanTreeNodeData extends TreeNodeData {
  question?: string;
  answer?: string;
  explored?: boolean;
}

export type TreeEdgeKind = "main" | "followup" | "drift" | "related";

export interface LaidOutNode {
  data: FeynmanTreeNodeData;
  x: number;
  y: number;
}

export interface LaidOutEdge {
  /** 起点节点 index。 */
  from: number;
  /** 终点节点 index。 */
  to: number;
  kind: TreeEdgeKind;
}

export interface TreeLayout {
  nodes: LaidOutNode[];
  edges: LaidOutEdge[];
  width: number;
  height: number;
}

// v2.0.1 需求3：整体协调缩小（默认 zoom 0.75 下节点/连线/字号成比例收紧）。
// 只改常量不改规则：主干纵排、追问缩进、related 命中等几何关系原样保留。
const TRUNK_X = 36;
const TOP_Y = 40;
const ROW_GAP = 56;
const BRANCH_INDENT = 54;
const NODE_R = 13;
const PAD = 36;

/**
 * 计算树布局。
 *
 * 规则：
 * - 主干（is_followup=false）按 index 升序纵排，x 固定；
 * - 追问枝挂在 parent 下方右侧，深度每层再缩进；同一 parent 的多条追问依次下排；
 * - related 存**节点序号**（后端契约 list[int]）：命中已落位节点才画虚线关联边
 *   （未命中/自环不画，避免悬空线）。
 */
export function layoutTree(nodes: FeynmanTreeNodeData[]): TreeLayout {
  const laidOut: LaidOutNode[] = [];
  const byIndex = new Map<number, LaidOutNode>();
  const edges: LaidOutEdge[] = [];
  if (nodes.length === 0) {
    return { nodes: laidOut, edges, width: 0, height: 0 };
  }

  const sorted = [...nodes].sort((a, b) => a.index - b.index);
  const trunk = sorted.filter((n) => !n.is_followup);
  const followups = sorted.filter((n) => n.is_followup);

  let cursorY = TOP_Y;
  for (const n of trunk) {
    const placed: LaidOutNode = { data: n, x: TRUNK_X, y: cursorY };
    laidOut.push(placed);
    byIndex.set(n.index, placed);
    cursorY += ROW_GAP;
  }

  /** 追问枝深度（parent 链回溯，防环上限）。 */
  function depthOf(n: FeynmanTreeNodeData): number {
    let depth = 1;
    let parent = n.parent_index;
    const seen = new Set<number>([n.index]);
    while (parent !== null && !seen.has(parent)) {
      seen.add(parent);
      const p = byIndex.get(parent);
      if (p === undefined) {
        break;
      }
      if (p.data.is_followup) {
        depth += 1;
        parent = p.data.parent_index;
      } else {
        break;
      }
    }
    return depth;
  }

  // 追问按 parent 分组，组内按 index 排；parent 未落位（脏数据）挂到末尾右侧。
  const groups = new Map<number, FeynmanTreeNodeData[]>();
  for (const f of followups) {
    const key = f.parent_index ?? -1;
    const list = groups.get(key) ?? [];
    list.push(f);
    groups.set(key, list);
  }
  for (const [parentIndex, group] of groups) {
    const parent = byIndex.get(parentIndex);
    const baseY = parent !== undefined ? parent.y : cursorY - ROW_GAP;
    const depth = group[0] !== undefined ? depthOf(group[0]) : 1;
    group.forEach((f, i) => {
      const placed: LaidOutNode = {
        data: f,
        x: TRUNK_X + BRANCH_INDENT * depth,
        y: baseY + ROW_GAP * (i + 1),
      };
      laidOut.push(placed);
      byIndex.set(f.index, placed);
    });
  }

  // 结构边：主干相邻实线；追问挂 parent（偏航橙）。
  for (let i = 1; i < trunk.length; i += 1) {
    edges.push({ from: trunk[i - 1].index, to: trunk[i].index, kind: "main" });
  }
  for (const f of followups) {
    if (f.parent_index !== null && byIndex.has(f.parent_index)) {
      edges.push({
        from: f.parent_index,
        to: f.index,
        kind: f.drift ? "drift" : "followup",
      });
    }
  }
  // related 虚线：节点序号命中已落位节点才画，去重（无向），自环跳过。
  const seenPairs = new Set<string>();
  for (const n of sorted) {
    for (const idx of n.related) {
      const target = laidOut.find((p) => p.data.index === idx && p.data.index !== n.index);
      if (target === undefined) {
        continue;
      }
      const pair = [Math.min(n.index, target.data.index), Math.max(n.index, target.data.index)].join("-");
      if (seenPairs.has(pair)) {
        continue;
      }
      seenPairs.add(pair);
      edges.push({ from: n.index, to: target.data.index, kind: "related" });
    }
  }

  const width = Math.max(...laidOut.map((p) => p.x)) + NODE_R + PAD;
  const height = Math.max(...laidOut.map((p) => p.y)) + NODE_R + PAD;
  return { nodes: laidOut, edges, width, height };
}

/** 分叉判定：主干上判定非 correct 的节点可点 ★ 继续追问。
 * v1.9：verdict=null（待判定/兜底节点）不算分叉——没有判定就没有分叉依据。 */
export function isForkNode(n: FeynmanTreeNodeData): boolean {
  return !n.is_followup && n.verdict !== null && n.verdict !== "correct";
}

/** 判定→中文（§5.3 展示层映射；后端枚举不动）。 */
export const VERDICT_LABELS: Record<string, string> = {
  correct: "正确",
  partial: "部分正确",
  wrong: "错误",
  vague: "含糊",
  unanswered: "未作答",
};

export function verdictLabel(verdict: string | null): string {
  if (verdict === null) {
    return "待判定";
  }
  return VERDICT_LABELS[verdict] ?? verdict;
}