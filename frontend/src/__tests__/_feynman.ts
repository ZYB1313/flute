/** 费曼测试共用的数据构造。 */
import type { FeynmanNode, FeynmanSession, FeynmanStreamEvent } from "@/api/feynman";

export function node(id: string, over: Partial<FeynmanNode> = {}): FeynmanNode {
  return {
    id,
    parent_id: null,
    kind: "main",
    ordinal: 1,
    concept: id,
    chapter: "函数极限",
    status: "pending",
    verdict: null,
    confused: false,
    by_user: false,
    gap: "",
    question: "",
    answer: "",
    feedback: "",
    messages: [],
    ...over,
  };
}

/** 三个知识点、还没出题的一轮。 */
export function round(over: Partial<FeynmanSession> = {}): FeynmanSession {
  return {
    id: "s1",
    title: "函数极限",
    chapters: ["函数极限"],
    level: "beginner",
    persona: "student",
    guide: "exam",
    status: "active",
    skipped_points: [],
    current_node_id: "m1",
    created_at: "2026-12-22T12:00:00Z",
    finished_at: null,
    total: 3,
    answered: 0,
    mastered: 0,
    branches: 0,
    branches_open: 0,
    nodes: [
      node("m1", { ordinal: 1, concept: "夹逼准则" }),
      node("m2", { ordinal: 2, concept: "两个重要极限" }),
      node("m3", { ordinal: 3, concept: "Heine定理" }),
    ],
    ...over,
  };
}

/** 第一题答错、长出一条分叉、第二题已出好。 */
export function forked(over: Partial<FeynmanSession> = {}): FeynmanSession {
  return round({
    answered: 1,
    branches: 1,
    branches_open: 1,
    nodes: [
      node("m1", {
        ordinal: 1,
        concept: "夹逼准则",
        status: "judged",
        verdict: "partial",
        question: "夹逼准则怎么用？",
        answer: "用两边夹住",
        feedback: "漏了一个条件。",
        gap: "没说两边极限相等",
      }),
      node("m2", { ordinal: 2, concept: "两个重要极限", status: "asked", question: "第二题？" }),
      node("m3", { ordinal: 3, concept: "Heine定理" }),
      node("b1", {
        parent_id: "m1",
        kind: "branch",
        ordinal: 4,
        concept: "两边相等",
        status: "open",
        gap: "没说两边极限相等",
      }),
    ],
    ...over,
  });
}

export async function* emit(
  ...events: FeynmanStreamEvent[]
): AsyncGenerator<FeynmanStreamEvent> {
  for (const event of events) yield event;
}

export const done: FeynmanStreamEvent = { type: "done" };
