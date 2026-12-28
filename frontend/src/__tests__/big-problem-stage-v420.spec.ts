/**
 * v4.2.0 首页大问题舞台：子问题链、下一问、指针预览与跳转。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

vi.mock("@/api/pbl", () => ({
  fetchPaths: vi.fn(),
  fetchFacets: vi.fn(),
}));

import { fetchFacets, fetchPaths } from "@/api/pbl";
import BigProblemStage from "@/components/pbl/BigProblemStage.vue";
import { greetingFor } from "@/utils/greeting";

const item = (code: string, question: string, progress: "new" | "active" | "done") => ({
  code,
  question,
  progress,
  title: "",
  hook: "",
  subject: "",
  dimension: "",
  dimension_label: "",
  difficulty: "",
  difficulty_label: "",
  lang: "",
  minutes: 20,
  tags: [],
  knowledge: [],
  source: "",
  act: 0,
  mastery: null,
});

const PATH = {
  code: "p-river",
  title: "给一条河设计防洪预警",
  intro: "",
  items: [
    item("m1", "水位怎么测", "done"),
    item("m2", "雨量怎么换算成流量", "new"),
    item("m3", "何时发预警", "new"),
  ],
  done: 1,
  total: 3,
  minutes: 60,
  knowledge: [],
  completed: false,
};

function mountStage() {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", component: { template: "<div />" } },
      { path: "/p", name: "project", component: { template: "<div />" } },
      { path: "/m/:code", name: "pbl-micro", component: { template: "<div />" } },
      { path: "/path/:code", name: "pbl-path", component: { template: "<div />" } },
    ],
  });
  return { wrapper: mount(BigProblemStage, { props: { name: "小明" }, global: { plugins: [router] } }), router };
}

describe("BigProblemStage", () => {
  it("显示大问题与子问题链，动作指向下一问", async () => {
    vi.mocked(fetchPaths).mockResolvedValue({ items: [PATH] } as never);
    const { wrapper, router } = mountStage();
    await flushPromises();
    expect(wrapper.text()).toContain(`${greetingFor()}，小明`);
    expect(wrapper.find('[data-test="home-big-title"]').text()).toBe("给一条河设计防洪预警");
    expect(wrapper.findAll(".stage__node")).toHaveLength(3);
    expect(wrapper.find('[data-test="home-big-focus"]').text()).toContain("雨量怎么换算成流量");
    const go = wrapper.find('[data-test="home-big-go"]');
    expect(go.text()).toContain("接着解决第 2 问");
    await go.trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.params.code).toBe("m2");
  });

  it("指针停在某一问：预览它的问题，动作改为从这一问开始", async () => {
    vi.mocked(fetchPaths).mockResolvedValue({ items: [PATH] } as never);
    const { wrapper } = mountStage();
    await flushPromises();
    await wrapper.find('[data-test="home-big-node-2"]').trigger("pointerenter");
    expect(wrapper.find('[data-test="home-big-focus"]').text()).toContain("何时发预警");
    expect(wrapper.find('[data-test="home-big-go"]').text()).toContain("从第 3 问开始");
  });

  it("没有大问题：退回问题库入口并给出题量", async () => {
    vi.mocked(fetchPaths).mockResolvedValue({ items: [] } as never);
    vi.mocked(fetchFacets).mockResolvedValue({ total: 42 } as never);
    const { wrapper, router } = mountStage();
    await flushPromises();
    expect(wrapper.text()).toContain("42");
    await wrapper.find('[data-test="home-big-go"]').trigger("click");
    await flushPromises();
    expect(router.currentRoute.value.name).toBe("project");
  });
});

describe("greetingFor：按时间换问候", () => {
  const at = (h: number, m = 0) => greetingFor(new Date(2026, 11, 27, h, m));
  it.each([
    [2, 0, "夜深了"],
    [9, 30, "上午好"],
    [10, 15, "上午的咖啡时间"],
    [12, 0, "中午好"],
    [13, 40, "午后小憩时刻"],
    [16, 0, "下午好"],
    [18, 0, "傍晚好"],
    [20, 0, "晚上好"],
    [23, 30, "夜深了"],
  ])("%i:%i → %s", (h, m, want) => {
    expect(at(h, m)).toBe(want);
  });
  it("清晨两种说法，同一天固定", () => {
    expect(["早上好", "清晨好"]).toContain(at(7));
    expect(at(7)).toBe(at(8, 30));
  });
});
