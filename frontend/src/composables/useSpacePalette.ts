/**
 * 知识库专属配色 + 玻璃图标色板。
 *
 * 视觉参照 reactbits 的 Glass Icons：一块**倾斜的彩色卡片**垫在半透明玻璃
 * 面板后面，玻璃有磨砂、边缘有高光，悬停时色卡轻微摆动。本模块只提供
 * 「每本书用哪个颜色」，具体玻璃质感由 GlassIcon.vue 的 CSS 实现。
 *
 * 为什么色板正好 10 色
 * ------------------
 * 对齐 Glass Icons 的 10 个预设（blue/purple/red/indigo/orange/green/teal/
 * pink/graphite/silver）。站主要求「配色用尽才可重复」，所以取色是
 * **按索引取模**而不是哈希：哈希会让第 2 本书就可能撞上第 1 本的颜色，
 * 而取模保证前 10 本书两两不同，第 11 本才回到第 1 色。
 *
 * 为什么不用哈希（与上一版的区别）
 * ------------------------------
 * 上一版按 slug 哈希，优点是「同一本书永远同色」，缺点是**早期就可能撞色**。
 * 站主明确要「用尽才重复」，这要求颜色分配与列表位置有关。代价是：书籍列表
 * 顺序变化时颜色会跟着变。取舍是接受的 —— 首页列表由后端按固定顺序返回，
 * 正常使用中顺序稳定；而「一眼能区分不同书」比「跨会话颜色恒定」更重要。
 */

/** 一本书的完整配色。 */
export interface SpacePalette {
  /** 主色：色卡渐变起点、图标描边、标题强调。 */
  hue: string;
  /** 渐变第二色：让色卡不是单色平涂。 */
  hue2: string;
  /** 柔和底色：卡片色晕、徽标背景。 */
  soft: string;
  /** 色名，供无障碍描述与 title。 */
  name: string;
}

/**
 * 十色板，顺序对齐 Glass Icons 预设。
 *
 * 每色都挑了在深色底（#0f1115 附近）与浅色底上对比度都够的值：hue 用于
 * 描边与文字，soft 用于大面积填充所以压低了不透明度。
 */
const PALETTES: readonly SpacePalette[] = [
  { hue: "#5b8cff", hue2: "#8ab4ff", soft: "rgba(91,140,255,0.14)", name: "blue" },
  { hue: "#9b6bff", hue2: "#bd9bff", soft: "rgba(155,107,255,0.14)", name: "purple" },
  { hue: "#e05555", hue2: "#ff8a8a", soft: "rgba(224,85,85,0.14)", name: "red" },
  { hue: "#5c6bff", hue2: "#8f9bff", soft: "rgba(92,107,255,0.14)", name: "indigo" },
  { hue: "#f0a020", hue2: "#ffc861", soft: "rgba(240,160,32,0.14)", name: "orange" },
  { hue: "#2fbf6b", hue2: "#63d996", soft: "rgba(47,191,107,0.14)", name: "green" },
  { hue: "#28b6d8", hue2: "#63d6ef", soft: "rgba(40,182,216,0.14)", name: "teal" },
  { hue: "#e0559b", hue2: "#ff85bd", soft: "rgba(224,85,155,0.14)", name: "pink" },
  { hue: "#6b7280", hue2: "#9ca3af", soft: "rgba(107,114,128,0.16)", name: "graphite" },
  { hue: "#94a3b8", hue2: "#cbd5e1", soft: "rgba(148,163,184,0.16)", name: "silver" },
];

/** 色板容量。导出供测试断言「前 N 本不撞色」。 */
export const PALETTE_COUNT = PALETTES.length;

/**
 * 按列表位置取配色，**用尽 10 色后才重复**。
 *
 * Args:
 *   index: 该书在列表中的位置（0 起）。负数或非法值退化为第一色。
 *
 * Returns:
 *   SpacePalette: 该位置的配色。index 与 index+10 同色，这是刻意的。
 */
export function spacePaletteByIndex(index: number): SpacePalette {
  if (!Number.isFinite(index) || index < 0) return PALETTES[0];
  return PALETTES[Math.floor(index) % PALETTES.length];
}

/**
 * 知识库图标里显示的两字缩写。
 *
 * 中文取前两字（「高等数学」→「高等」），英文取词首字母（「Linear Algebra」
 * →「LA」）。比 emoji 更能指认具体是哪本书，且对比度可控。
 */
export function spaceInitials(name: string): string {
  // 接口异常时条目字段可能缺失，name 兜底为空串走「库」占位，不能抛 TypeError。
  const trimmed = name?.trim() ?? "";
  if (!trimmed) return "库";
  if (/[\u4e00-\u9fff]/.test(trimmed)) {
    return trimmed.slice(0, 2);
  }
  const words = trimmed.split(/\s+/).filter(Boolean);
  if (words.length >= 2) {
    return (words[0][0] + words[1][0]).toUpperCase();
  }
  return trimmed.slice(0, 2).toUpperCase();
}
