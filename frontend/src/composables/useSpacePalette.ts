/**
 * 知识库专属配色。
 *
 * 为什么需要它：首页原来每张卡片都是同一个 📚 emoji + 同一套灰底，八本书长得
 * 一模一样，读者只能靠读标题区分。给每本书一个**稳定**的专属色后，扫一眼色块
 * 就能定位，卡片本身也成了这本书的视觉标识。
 *
 * 稳定性靠 slug 哈希而不是数组下标：下标会随列表排序、新增、授权变化而漂移，
 * 今天蓝色的书明天变绿色，反而破坏记忆。哈希只依赖 slug，同一本书在任何设备、
 * 任何顺序下都是同一个颜色。
 *
 * 色相取自「学科」的联想：分析=靛蓝、代数=青绿、概率=琥珀、几何=品红……
 * 但分配是哈希的，所以这里只保证**色板本身**在深浅两种主题下都可读，
 * 不保证某本书一定拿到某个语义色。
 */

/** 一个知识库的完整配色。 */
export interface SpacePalette {
  /** 主色：图标描边、标题强调、悬停光晕。 */
  hue: string;
  /** 柔和底色：图标内填充、徽标背景。 */
  soft: string;
  /** 渐变第二色：让图标不是单色平涂。 */
  hue2: string;
  /** 人类可读的色名，供 title 属性与无障碍描述。 */
  name: string;
}

/**
 * 八色学科色板。
 *
 * 每个色相都挑了在深色底（#0f1115 附近）与浅色底上对比度都够的值：
 * 主色用于 2px 描边和文字，soft 用于大面积填充所以压低了饱和与亮度。
 */
const PALETTES: readonly SpacePalette[] = [
  { hue: "#5b8cff", hue2: "#8ab4ff", soft: "rgba(91,140,255,0.14)", name: "靛蓝" },
  { hue: "#2fbf9b", hue2: "#5fd9bb", soft: "rgba(47,191,155,0.14)", name: "青绿" },
  { hue: "#f0a020", hue2: "#ffc861", soft: "rgba(240,160,32,0.14)", name: "琥珀" },
  { hue: "#e0559b", hue2: "#ff85bd", soft: "rgba(224,85,155,0.14)", name: "品红" },
  { hue: "#9b6bff", hue2: "#bd9bff", soft: "rgba(155,107,255,0.14)", name: "紫罗兰" },
  { hue: "#28b6d8", hue2: "#63d6ef", soft: "rgba(40,182,216,0.14)", name: "湖蓝" },
  { hue: "#e2603f", hue2: "#ff8f6b", soft: "rgba(226,96,63,0.14)", name: "赤陶" },
  { hue: "#7cb342", hue2: "#a5d66b", soft: "rgba(124,179,66,0.14)", name: "橄榄" },
];

/**
 * 稳定字符串哈希（FNV-1a 变体）。
 *
 * 不用 `Math.random`、不用 `Date.now`：那样每次渲染颜色都在变。
 * 也不用数组下标：列表顺序一变颜色就漂移。
 */
function hashSlug(slug: string): number {
  let h = 0x811c9dc5;
  for (let i = 0; i < slug.length; i += 1) {
    h ^= slug.charCodeAt(i);
    // 32 位 FNV 质数，用 imul 保证在 JS 里也是 32 位整数乘法。
    h = Math.imul(h, 0x01000193);
  }
  return h >>> 0;
}

/**
 * 取一个知识库的专属配色。
 *
 * Args:
 *   slug: 知识库标识（稳定、唯一）。空值退化为第一色，不抛错。
 *
 * Returns:
 *   SpacePalette: 该知识库固定的配色。同一 slug 永远得到同一结果。
 */
export function spacePalette(slug: string): SpacePalette {
  if (!slug) return PALETTES[0];
  return PALETTES[hashSlug(slug) % PALETTES.length];
}

/**
 * 知识库图标里显示的两字缩写。
 *
 * 中文取前两个字（「高等数学」→「高等」），英文取首字母大写（「Linear Algebra」
 * →「LA」）。比 emoji 更能指认具体是哪本书，且在深色底上对比度可控。
 */
export function spaceInitials(name: string): string {
  const trimmed = name.trim();
  if (!trimmed) return "库";
  // 含 CJK 就取前两字；否则按词取首字母。
  if (/[\u4e00-\u9fff]/.test(trimmed)) {
    return trimmed.slice(0, 2);
  }
  const words = trimmed.split(/\s+/).filter(Boolean);
  if (words.length >= 2) {
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  return trimmed.slice(0, 2).toUpperCase();
}
