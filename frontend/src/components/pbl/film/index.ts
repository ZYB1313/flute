/** 课程 code → 自动讲解动画（v4.1.0）。没有登记的课程不显示动画。 */
import { CONTROL_FILMS } from "./control";
import type { Film } from "./kit";

export const FILMS: Record<string, Film> = { ...CONTROL_FILMS };

export function filmFor(code: string | undefined): Film | null {
  return (code && FILMS[code]) || null;
}

export type { Film } from "./kit";
