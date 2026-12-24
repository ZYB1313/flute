/** 把正文 HTML 里的互动模块占位换成真正的组件（v-html 里不能直接写组件）。 */
import { getCurrentInstance, h, onBeforeUnmount, render } from "vue";

import NoteModule from "@/components/notes/NoteModule.vue";

export function useNoteModules(): { mount: (root: HTMLElement | null) => void } {
  const app = getCurrentInstance()?.appContext ?? null;
  let live: HTMLElement[] = [];

  function mount(root: HTMLElement | null): void {
    // 正文重渲染后旧占位已离开页面，对应组件要卸载，否则沙箱仍在后台跑。
    live = live.filter((el) => {
      if (root?.contains(el)) return true;
      render(null, el);
      return false;
    });
    for (const el of root?.querySelectorAll<HTMLElement>("[data-note-module]") ?? []) {
      if (live.includes(el)) continue;
      const node = h(NoteModule, { id: el.dataset.noteModule ?? "", title: el.dataset.title ?? "" });
      node.appContext = app;
      render(node, el);
      live.push(el);
    }
  }
  onBeforeUnmount(() => {
    for (const el of live) render(null, el);
    live = [];
  });
  return { mount };
}
