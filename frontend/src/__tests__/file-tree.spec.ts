/**
 * 目录树交互：文件夹**整行**点击即可展开/收起（不再只有三角箭头能展开）。
 *
 * NTree 用桩替换（真实组件虚拟滚动在 happy-dom 下不渲染行），但桩忠实模拟
 * naive-ui 的两条契约：
 * - `node-props({option})` 返回的行级事件绑到整行上；
 * - 点击行触发 `update:selected-keys`；点击三角箭头触发 `update:expanded-keys`
 *   且事件继续冒泡到行（生产代码必须自行排除箭头来源，避免双重切换）。
 */
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia, type Pinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { h, nextTick, type VNodeChild } from "vue";
import { createMemoryHistory, createRouter, type Router } from "vue-router";

vi.mock("naive-ui", () => ({
  NTree: {
    name: "NTree",
    props: [
      "data",
      "selectedKeys",
      "expandedKeys",
      "renderLabel",
      "nodeProps",
      "cancelable",
      "blockLine",
      "selectable",
      "virtualScroll",
    ],
    emits: ["update:selected-keys", "update:expanded-keys"],
    setup(props: Record<string, unknown>, { emit }: { emit: (e: string, ...a: unknown[]) => void }) {
      return () => {
        const rows: ReturnType<typeof h>[] = [];
        const expanded = (props.expandedKeys as string[]) ?? [];
        interface Opt {
          key: string | number;
          label?: string;
          children?: Opt[];
        }
        const walk = (nodes: Opt[]): void => {
          for (const opt of nodes) {
            const extra =
              (props.nodeProps as ((p: { option: Opt }) => Record<string, unknown>) | undefined)?.({
                option: opt,
              }) ?? {};
            const key = String(opt.key);
            rows.push(
              h(
                "div",
                {
                  class: "stub-tree-row",
                  "data-key": key,
                  onClick: (e: MouseEvent) => {
                    (extra.onClick as ((ev: MouseEvent) => void) | undefined)?.(e);
                    emit("update:selected-keys", [opt.key]);
                  },
                },
                [
                  opt.children
                    ? h(
                        "span",
                        {
                          class: "n-tree-node-switcher",
                          onClick: () => {
                            emit(
                              "update:expanded-keys",
                              expanded.includes(key)
                                ? expanded.filter((k) => k !== key)
                                : [...expanded, key],
                            );
                          },
                        },
                        "▸",
                      )
                    : null,
                  (props.renderLabel as ((p: { option: Opt }) => VNodeChild) | undefined)?.({
                    option: opt,
                  }) ?? String(opt.label ?? ""),
                ],
              ),
            );
            if (opt.children && expanded.includes(key)) walk(opt.children);
          }
        };
        walk((props.data as Opt[]) ?? []);
        return h("div", { class: "stub-tree" }, rows);
      };
    },
  },
}));

import type { NodeOut } from "@/api/types";
import FileTree from "@/components/tree/FileTree.vue";
import { useReaderStore } from "@/stores/reader";

function node(overrides: Partial<NodeOut> & { id: string; title: string }): NodeOut {
  return {
    parent_id: null,
    path: overrides.title,
    kind: "md",
    sort_order: 0,
    is_starred: false,
    backlink_count: 0,
    published_status: "published",
    ...overrides,
  } as unknown as NodeOut;
}

let pinia: Pinia;
let router: Router;

beforeEach(async () => {
  pinia = createPinia();
  setActivePinia(pinia);
  const blank = { template: "<div />" };
  router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "home", component: blank },
      { path: "/s/:slug", name: "space", component: blank },
      { path: "/s/:slug/n/:nodeId", name: "doc", component: blank },
    ],
  });
  await router.push("/");
  await router.isReady();
});

function seedTree(): ReturnType<typeof useReaderStore> {
  const store = useReaderStore();
  store.currentSpaceSlug = "math";
  store.flatNodes = [
    node({ id: "f1", title: "第一章", kind: "folder" }),
    node({ id: "n1", title: "极限", parent_id: "f1", sort_order: 0 }),
    node({ id: "n2", title: "连续", parent_id: "f1", sort_order: 1 }),
  ];
  store.expandedKeys = [];
  return store;
}

function mountTree(): ReturnType<typeof mount> {
  return mount(FileTree, { global: { plugins: [pinia, router] } });
}

describe("FileTree：文件夹整行点击展开/收起", () => {
  it("点击文件夹行（非箭头）即展开，子文档可见；再点一次收起", async () => {
    const store = seedTree();
    const wrapper = mountTree();
    await nextTick();

    expect(wrapper.find("[data-key='n1']").exists()).toBe(false);
    const row = wrapper.find("[data-key='f1']");
    // 点击行本体（target 是行，不是三角箭头）。
    await row.trigger("click");
    await nextTick();
    expect(store.expandedKeys).toContain("f1");
    expect(wrapper.find("[data-key='n1']").exists()).toBe(true);

    await wrapper.find("[data-key='f1']").trigger("click");
    await nextTick();
    expect(store.expandedKeys).not.toContain("f1");
    expect(wrapper.find("[data-key='n1']").exists()).toBe(false);
    wrapper.unmount();
  });

  it("点击三角箭头只切换一次（行级处理不得把箭头点击再翻转回去）", async () => {
    const store = seedTree();
    const wrapper = mountTree();
    await nextTick();

    await wrapper.find("[data-key='f1'] .n-tree-node-switcher").trigger("click");
    await nextTick();
    expect(store.expandedKeys).toContain("f1");
    expect(wrapper.find("[data-key='n1']").exists()).toBe(true);
    wrapper.unmount();
  });

  it("点击文档行仍导航到文档页（原有行为不回归）", async () => {
    const store = seedTree();
    store.expandedKeys = ["f1"];
    const wrapper = mountTree();
    await nextTick();

    await wrapper.find("[data-key='n1']").trigger("click");
    await vi.waitFor(() => expect(router.currentRoute.value.name).toBe("doc"));
    expect(router.currentRoute.value.params).toEqual({ slug: "math", nodeId: "n1" });
    wrapper.unmount();
  });
});