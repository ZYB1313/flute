/**
 * 前端侧 frontmatter 剥离（F4）。
 *
 * 为什么后端已剥离、前端还要再剥一次
 * --------------------------------
 * 后端 `parse_frontmatter` 在**导入时**把 frontmatter 拆进 `frontmatters` 表，
 * 正文列存的是剥离后的 body。但渲染入口不止「读已导入的正文」一条：
 * 本地草稿、将来的编辑预览、以及任何直接把原始 md 交给渲染器的调用方，
 * 拿到的都是**带 frontmatter 的原文**。F4 要求「frontmatter 不得作为正文文本
 * 出现在页面上」是对**页面**的要求，所以最后一道闸必须在渲染器里。
 *
 * 这一层是幂等的：已剥离的正文再过一次不变（正对照由测试钉住），
 * 所以正常路径不会因为它多付代价，异常路径也不会漏。
 *
 * 只剥离开头那一段
 * --------------
 * 正文中间的 `---` 是合法的水平分隔线（语料里有用到），不能一并砍掉。
 * 判据是「第一行就是 ---」且能找到独占一行的闭合 ---，与后端同一口径。
 */

/** 匹配文档开头的 frontmatter 块（含闭合分隔线与其后的换行）。 */
const FRONTMATTER_BLOCK = /^\ufeff?---\r?\n[\s\S]*?\r?\n---[ \t]*(?:\r?\n|$)/;

/**
 * 剥掉开头的 frontmatter，返回正文。
 *
 * 不解析 YAML：前端只需要「别显示它」，字段语义由后端的 frontmatters 表承担。
 * 在这里引一个 YAML 解析器会白白增加打包体积，而且解析失败时的行为反而更难保证。
 *
 * Args:
 *   text: 可能带 frontmatter 的原始文本。
 *
 * Returns:
 *   string: 剥离后的正文；无 frontmatter 时原样返回。
 */
export function stripFrontmatter(text: string): string {
  const source = text || "";
  const match = FRONTMATTER_BLOCK.exec(source);
  if (!match) {
    return source;
  }
  return source.slice(match[0].length);
}
