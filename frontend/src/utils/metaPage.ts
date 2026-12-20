/**
 * 非正文元信息页判定（v1.7 需求6）。
 *
 * 镜像后端 ``quiz_service.is_meta_page`` 的口径：路径落在 00-Dashboard 类
 * 文件夹下，或标题命中元信息模式。综合测试「一键全选正文」必须排除它们，
 * 与命题资料排除同一口径（前后端一致性由测试钉住）。
 */

const META_TITLE_RE =
  /学习地图|学习路径图|看板|dashboard|错因|易错陷阱|组卷|自测卷|测试卷|内容地图|快速参考|篇幅地图|来源核验/i;

/**
 * 习题章节判定（1.2.1 任务二，与后端 quiz_service.is_exercise_page 同口径）。
 *
 * 真实语料的习题形态：每章一份「NN-章名练习.md」（微积分上），以及
 * 「习题/练习/practice」命名的册子。数字前缀本身不是习题特征
 * （concepts/05-不定积分.md 是正文），只认「练习/习题/practice」字样。
 */
const EXERCISE_RE = /练习|习题|practice/i;

/**
 * 是否为非正文页（学习导引/测试卷/看板等）。
 *
 * @param title 节点标题。
 * @param path 节点路径（可空串）。
 * @returns true 表示非正文，综合测试不得选。
 */
export function isMetaPage(title: string, path: string): boolean {
  if (path.includes("00-Dashboard")) return true;
  return META_TITLE_RE.test(title);
}

/**
 * 是否为习题章节（费曼/命题均不得以其为对象）。
 *
 * @param title 节点标题。
 * @param path 节点路径（可空串）。
 * @returns true 表示习题章节。
 */
export function isExercisePage(title: string, path: string): boolean {
  return EXERCISE_RE.test(title) || EXERCISE_RE.test(path);
}

/**
 * 可命题的正文笔记（V2.3.0 单章速测任选一篇）。与 {@link bodyChapters} 同口径，
 * 但保留路径：同名笔记要各列一条，选中后按路径认准是哪一篇。
 *
 * @param nodes 扁平节点列表（reader.flatNodes 形状）。
 * @returns 标题与路径，保持目录顺序。
 */
export function bodyNotes(
  nodes: Array<{ kind: string; title: string; path?: string | null }>,
): Array<{ title: string; path: string }> {
  return nodes
    .filter(
      (n) =>
        n.kind === "md" && !isMetaPage(n.title, n.path ?? "") && !isExercisePage(n.title, n.path ?? ""),
    )
    .map((n) => ({ title: n.title, path: n.path ?? "" }));
}

/**
 * 从扁平节点里筛出可选正文章节（kind=md、非元信息页且非习题章节）。
 *
 * @param nodes 扁平节点列表（reader.flatNodes 形状）。
 * @returns 正文章节标题列表（去重保序）。
 */
export function bodyChapters(
  nodes: Array<{ kind: string; title: string; path?: string | null }>,
): string[] {
  const out: string[] = [];
  for (const n of nodes) {
    if (n.kind !== "md") continue;
    if (isMetaPage(n.title, n.path ?? "")) continue;
    if (isExercisePage(n.title, n.path ?? "")) continue;
    if (!out.includes(n.title)) out.push(n.title);
  }
  return out;
}
