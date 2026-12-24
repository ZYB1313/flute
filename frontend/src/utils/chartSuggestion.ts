import type { ChartKind } from "@/api/charts";

/** 能从一段回答自动建议的图解；互动模块由用户在笔记里主动发起。 */
type DiagramKind = Exclude<ChartKind, "interactive_html" | "own_html">;

export interface ChartProposal {
  kind: DiagramKind;
  label: string;
  reason: string;
}

const RULES: { kind: DiagramKind; pattern: RegExp }[] = [
  {
    kind: "comparison_table",
    pattern: /区别|对比|比较|异同|相比|共同点?|不同点?|优缺点|VS|vs|联系与区别/,
  },
  {
    kind: "flowchart",
    pattern: /步骤|流程|过程|首先|其次|然后|接着|最后|阶段|顺序|如何|怎么|证明|推导|算法/,
  },
  {
    kind: "function_plot",
    pattern: /函数|图像|曲线|参数|单调|极值|最值|变化率|导数|积分|斜率|方程|sin|cos|极限/,
  },
  {
    kind: "geometry",
    pattern: /几何|三角形|圆形|圆心|角度|内角|外角|平行|垂直|相切|切线|向量|面积|体积|坐标|椭圆|双曲线|抛物线|立体/,
  },
  {
    kind: "concept_map",
    pattern: /概念|关系|属于|组成|包括|分类|定义|原理|性质|刻画|本质|含义/,
  },
];

const KIND_LABELS: Record<DiagramKind, string> = {
  concept_map: "概念关系图",
  comparison_table: "对比表",
  flowchart: "分步流程图",
  function_plot: "参数 / 函数图像",
  geometry: "几何探索",
};

const KIND_REASONS: Record<DiagramKind, string> = {
  concept_map:
    "会生成概念关系图：把关键概念画成节点，用带标签的连线标出从属、因果或并列关系，先看整体结构，再顺着分支逐条理解。",
  comparison_table:
    "会生成对比表：把要比较的对象放进同一张表的行与列，按共同维度并排对照，逐项看清差异和共同点。",
  flowchart:
    "会生成分步流程图：把过程拆成有先后顺序的环节，用箭头串起每一步，并标出关键条件与结论，顺着路径就能复盘推理。",
  function_plot:
    "会生成可调参数的函数图像：在坐标系里画出曲线，标出关键点与变化趋势，拖动参数观察图像如何随参数改变。",
  geometry:
    "会生成可交互的几何图：把已知条件画成点、线、角或圆，配合辅助线与分步标注，直观看出位置关系和推理依据。",
};

/**
 * Cues used only to rank the already-recommended kinds. These avoid generic
 * interrogatives such as 如何/怎么, which would otherwise drown out the topic;
 * the public `recommendChartKinds` list keeps its original broad rules.
 */
const PROPOSAL_CUES: Record<DiagramKind, RegExp> = {
  comparison_table: /区别|对比|比较|异同|相比|共同点?|不同点?|优缺点|差异|对照|VS|vs|联系与区别/g,
  flowchart:
    /步骤|流程|分步|过程|先后|顺序|阶段|首先|其次|然后|接着|最后|证明|推导|算法|操作|求解/g,
  function_plot:
    /函数|图像|曲线|参数|单调|极值|最值|变化率|导数|积分|斜率|方程|sin|cos|tan|极限|解析式|坐标系/g,
  geometry:
    /几何|三角形|圆形|圆心|角度|内角|外角|平行|垂直|相切|切线|向量|面积|体积|坐标|椭圆|双曲线|抛物线|立体|辅助线|相似|全等/g,
  concept_map: /概念|关系|属于|组成|包括|分类|定义|原理|性质|刻画|本质|含义|联系|框架|梳理/g,
};

// Explicit compare/explain prompts matter more than an incidental topic hook.
const QUESTION_WEIGHT: Record<DiagramKind, number> = {
  comparison_table: 5,
  flowchart: 3,
  function_plot: 3,
  geometry: 3,
  concept_map: 2,
};

const ANSWER_WEIGHT = 1;

function hasCue(text: string, pattern: RegExp): boolean {
  return new RegExp(pattern.source, pattern.flags.replace("g", "")).test(text);
}

function hasUsableAnswer(answer: string): boolean {
  // 70 字曾把大多数正常短答挡在入口外；12 字起即可交给模型判断，
  // 只有极短碎片、拒答和错误文本才不显示生图入口。
  if (answer.trim().length < 12) return false;
  return !/本书未收录|无法回答|暂时无法回答|回答中断|生图失败/.test(answer);
}

/** Suggest chart kinds; a substantive answer with no cue still gets a concept map. */
export function recommendChartKinds(question: string, answer: string): DiagramKind[] {
  const text = `${question}\n${answer}`.slice(0, 12000);
  if (!hasUsableAnswer(answer)) return [];
  const selected = RULES.filter((item) => item.pattern.test(text)).map((item) => item.kind);
  if (selected.length === 0) return ["concept_map"];
  return selected.slice(0, 4);
}

/**
 * Pick one deterministic chart proposal from the question and completed answer.
 *
 * Returns null only when the answer is too short or is an error/refusal.
 * A substantive answer without a keyword cue falls back to a concept map.
 * There is no random choice: ties follow RULES order.
 */
export function proposeChart(question: string, answer: string): ChartProposal | null {
  const kinds = recommendChartKinds(question, answer);
  if (kinds.length === 0) return null;

  const q = question.slice(0, 4000);
  const a = answer.slice(0, 12000);
  const scores = new Map<DiagramKind, number>();
  for (const kind of kinds) {
    const cue = PROPOSAL_CUES[kind];
    const questionHits = hasCue(q, cue) ? QUESTION_WEIGHT[kind] : 0;
    const answerHits = hasCue(a, cue) ? ANSWER_WEIGHT : 0;
    scores.set(kind, questionHits + answerHits);
  }

  let best = kinds[0]!;
  let bestScore = scores.get(best) ?? 0;
  for (const kind of kinds.slice(1)) {
    const score = scores.get(kind) ?? 0;
    if (score > bestScore) {
      best = kind;
      bestScore = score;
    }
  }

  return {
    kind: best,
    label: KIND_LABELS[best],
    reason: KIND_REASONS[best],
  };
}
