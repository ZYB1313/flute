/**
 * 真实语料快照测试的共享装置（F 组门禁）。
 *
 * 为什么单独一个文件
 * ----------------
 * 三项门禁（全量渲染快照 / 锚点抽样 / LaTeX 归一化）原先挤在同一个 spec 里，
 * 而 vitest 的 isolate 是**文件级**的：同一文件内的多个 it 必然共享同一个
 * jsdom document。真实语料 75 篇、8934 处公式，每篇解析出数万节点，
 * 三项连跑时前一项的 DOM 簿记叠到后一项上，4GB 默认堆被打爆。
 *
 * 实测证据：三项**单独跑各自都通过**（快照 71s、锚点 269/269、归一化 1 项），
 * 连跑必 OOM。所以拆成三个 spec、各自独占进程，是唯一既不放宽断言、
 * 也不靠 `--max-old-space-size` 掩盖问题的修法。
 *
 * 本文件只提供路径与读取工具，不含任何断言 —— 断言留在各自的 spec 里，
 * 这样「哪条门禁失败」一眼可见。
 */

import { existsSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";

/** 语料解压目录（由 scripts 侧准备）。 */
export const VAULT = "C:/kb-site/.tmp-f-probe/vault";

/**
 * 递归收集语料里的 md 文件。
 *
 * Args:
 *   dir: 起始目录。
 *
 * Returns:
 *   string[]: 绝对路径列表。
 */
export function collectMarkdown(dir: string): string[] {
  const out: string[] = [];
  for (const name of readdirSync(dir)) {
    const full = join(dir, name);
    if (statSync(full).isDirectory()) {
      out.push(...collectMarkdown(full));
    } else if (name.toLowerCase().endsWith(".md")) {
      out.push(full);
    }
  }
  return out;
}

/**
 * 是否启用重型语料验收。
 *
 * 常规 `vitest run` 跳过：它要渲染 75 个真实文件、近 9000 处公式，耗时数分钟，
 * 且依赖临时解压目录。要跑时显式设 `KB_VAULT_SNAPSHOT=1`。跳过而非静默变成
 * 0 断言的假通过 —— 后者会让门禁看起来绿了却什么都没验。
 */
export const enabled = process.env.KB_VAULT_SNAPSHOT === "1";

/** 语料是否就位（启用且目录存在）。 */
export const available = enabled && existsSync(VAULT);

/** 语料文件清单（未启用时为空数组）。 */
export const files = available ? collectMarkdown(VAULT) : [];

/** 全量渲染远超默认 5 秒，给到 10 分钟。 */
export const LONG = 600_000;

/**
 * 让出事件循环一个宏任务。
 *
 * 为什么重型语料测试必须调它
 * ------------------------
 * vitest 的 worker 通过 birpc 与主进程通信，而 birpc 的超时是**硬编码 60 秒**、
 * 没有配置开关（查过 dist/chunks/rpc.*.js）。渲染 75 篇真实语料是一个同步 for
 * 循环，全程占着事件循环上百秒，worker 期间无法应答 RPC —— 于是主进程判
 * `Timeout calling "onTaskUpdate"`，断言明明通过、退出码却是 1。
 *
 * 每处理完一个文件 await 一次，循环就有机会处理挂起的 RPC 与定时器。这不影响
 * 任何断言，也不改变抽样口径，只是让长任务能与运行器共存。
 *
 * Returns:
 *   Promise<void>: 下一个宏任务开始时 resolve。
 */
export function yieldToEventLoop(): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, 0));
}

/**
 * 读一篇语料并按生产口径截断。
 *
 * 后端 `doc_truncate_kb=200`，所以验收也按 200KB 截断 —— 用整篇 692KB 教材
 * 去渲染，验的是生产里不会发生的形态。
 *
 * Args:
 *   file: 绝对路径。
 *
 * Returns:
 *   string: 截断后的原文。
 */
export function readCapped(file: string): string {
  return readFileSync(file, "utf8").slice(0, 200 * 1024);
}

/**
 * 去掉路径前缀，得到便于阅读的相对名。
 *
 * Args:
 *   file: 绝对路径。
 *
 * Returns:
 *   string: 相对语料根的路径。
 */
export function shortName(file: string): string {
  return file.replace(VAULT + "/", "");
}
