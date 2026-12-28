/**
 * v4.2.0 首页问候语：按本地时间换说法。
 *
 * 每个时段可有几种说法，同一天里固定用同一句（按日期取），刷新不会跳来跳去，
 * 换一天才换说法。
 */

interface Slot {
  /** 起始时刻（含），以分钟计。 */
  from: number;
  lines: string[];
}

const SLOTS: Slot[] = [
  { from: 0, lines: ["夜深了"] },
  { from: 5 * 60, lines: ["早上好", "清晨好"] },
  { from: 9 * 60, lines: ["上午好"] },
  { from: 10 * 60, lines: ["上午的咖啡时间"] },
  { from: 11 * 60 + 30, lines: ["中午好"] },
  { from: 13 * 60, lines: ["午后小憩时刻"] },
  { from: 14 * 60 + 30, lines: ["下午好"] },
  { from: 17 * 60 + 30, lines: ["傍晚好"] },
  { from: 19 * 60, lines: ["晚上好"] },
  { from: 23 * 60, lines: ["夜深了"] },
];

export function greetingFor(now: Date = new Date()): string {
  const minutes = now.getHours() * 60 + now.getMinutes();
  let slot = SLOTS[0]!;
  for (const s of SLOTS) if (minutes >= s.from) slot = s;
  const day = now.getFullYear() * 400 + now.getMonth() * 31 + now.getDate();
  return slot.lines[day % slot.lines.length]!;
}
