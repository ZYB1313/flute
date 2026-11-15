/**
 * `markdown-it-task-lists` 的最小类型声明。
 *
 * 该包未随附 .d.ts，也没有对应的 @types 包。这里只声明本项目实际用到的形状：
 * 一个 markdown-it 插件函数 + 两个选项。不猜造没用到的 API —— 声明得比实际宽
 * 会让类型检查形同虚设，声明得比实际窄又会在升级时误报。
 */
declare module "markdown-it-task-lists" {
  import type MarkdownIt from "markdown-it";

  interface TaskListsOptions {
    /** 复选框是否可交互。false 时渲染成 disabled，仅作展示。 */
    enabled?: boolean;
    /** 是否把复选框包进 <label>，让整行文字可点。 */
    label?: boolean;
    /** 把 <label> 放在复选框之后（默认之前）。 */
    labelAfter?: boolean;
  }

  const taskLists: (md: MarkdownIt, options?: TaskListsOptions) => void;
  export default taskLists;
}
