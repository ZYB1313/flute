import type { ChartKind } from "@/api/charts";

const RULES: { kind: ChartKind; pattern: RegExp }[] = [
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

/** Suggest chart kinds only when the question/reply gives them a real hook. */
export function recommendChartKinds(question: string, answer: string): ChartKind[] {
  const text = `${question}\n${answer}`.slice(0, 12000);
  if (answer.trim().length < 70) return [];
  if (/本书未收录|无法回答|回答中断|生图失败/.test(answer)) return [];
  const selected = RULES.filter((item) => item.pattern.test(text)).map((item) => item.kind);
  return selected.slice(0, 4);
}
