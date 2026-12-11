/**
 * 英文标记 → 中文的**展示层**映射（v1.8 §5.3）。
 *
 * 后端枚举与存量数据一律不动：这里只做上屏前的翻译。未知值（含存量中文旧值，
 * 如「熟悉」）原样返回，不吞不改写——旧看板数据必须继续可读（硬红线）。
 */

/** 章节掌握度 level（mastery_service 的 LEVELS）。 */
export const LEVEL_ZH: Record<string, string> = {
  weak: "薄弱",
  fair: "半掌握",
  good: "良好",
  mastered: "已掌握",
};

/** 概念掌握状态 status（compute_mastery）。 */
export const STATUS_ZH: Record<string, string> = {
  passed: "已通过",
  weak: "薄弱",
  half: "半掌握",
  mastered: "已掌握",
};

/** 命题难度 difficulty。 */
export const DIFFICULTY_ZH: Record<string, string> = {
  easy: "基础",
  medium: "进阶",
  hard: "挑战",
};

export function zhLevel(level: string): string {
  return LEVEL_ZH[level] ?? level;
}

export function zhStatus(status: string): string {
  return STATUS_ZH[status] ?? status;
}

export function zhDifficulty(difficulty: string): string {
  return DIFFICULTY_ZH[difficulty] ?? difficulty;
}
