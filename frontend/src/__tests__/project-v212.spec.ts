/**
 * V2.1.2 需求6（做/PBL）：项目工作台前端骨架。
 *
 * 用户口径「视觉上的后端先不用做」→ 项目/卡点全部走本地 pinia + localStorage，
 * 手动建卡点（无竞赛素材库）。本文件钉住：
 * * store：建项目/建卡点/状态流转（待解决→求助中→已解决）/演算与下一步/
 *   引用 chip/日志/持久化与坏存储兜底；
 * * ProjectView：三栏装配、空态、建卡点、状态按钮、日志、右栏折叠；
 * * 源码契约：表面B 30px 点阵画布、callout 边线三态、既有断点 900/640、
 *   reduced-motion 降级、pointer:coarse ≥44px、外壳锁定+页面自滚动；
 * * 路由：/app/project 已登记（顶栏「做」组的落点）。
 *
 * 防泄露纪律：卡点卡不预置标准解法；AI 教练栏本期为占位说明，不接真实 AI。
 */

import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createMemoryHistory, createRouter } from "vue-router";

function src(rel: string): string {
  return readFileSync(fileURLToPath(new URL(rel, import.meta.url)), "utf-8");
}

/** 演算编辑器替身：只验 v-model 通路，公式管线另有专测。 */
vi.mock("@/components/solve/LatexStepEditor.vue", () => ({
  default: {
    name: "LatexStepEditor",
    props: ["modelValue", "placeholder", "disabled", "compact"],
    emits: ["update:modelValue"],
    template:
      '<textarea class="stub-step-editor" :value="modelValue" ' +
      '@input="$emit(\'update:modelValue\', $event.target.value)"></textarea>',
  },
}));

import { useProjectStore } from "@/stores/project";
import ProjectView from "@/views/ProjectView.vue";

const STORAGE_KEY = "kbsite.projects";

beforeEach(() => {
  setActivePinia(createPinia());
  localStorage.clear();
  vi.clearAllMocks();
});

describe("project store：本地项目与卡点（需求6，后端暂不做）", () => {
  it("建项目＋建卡点：默认待解决；持久化后新 store 能读回", () => {
    const store = useProjectStore();
    const pid = store.createProject("电赛电源设计", "电赛·电源纹波");
    const bid = store.addBlocker(pid, "输出纹波压不下来", "电赛·电源纹波");
    expect(store.projects).toHaveLength(1);
    const project = store.projects[0];
    expect(project.title).toBe("电赛电源设计");
    expect(project.blockers[0].title).toBe("输出纹波压不下来");
    expect(project.blockers[0].status).toBe("open");
    expect(project.blockers[0].source).toBe("电赛·电源纹波");

    // 持久化：换一个 pinia（模拟刷新）仍读得回。
    setActivePinia(createPinia());
    const reborn = useProjectStore();
    expect(reborn.projects).toHaveLength(1);
    expect(reborn.projects[0].blockers[0].id).toBe(bid);
    expect(localStorage.getItem(STORAGE_KEY)).toBeTruthy();
  });

  it("状态流转：待解决→求助中→已解决，每步写进项目日志", () => {
    const store = useProjectStore();
    const pid = store.createProject("智能车巡线");
    const bid = store.addBlocker(pid, "PID 参数整定");
    store.setBlockerStatus(pid, bid, "asking");
    expect(store.projects[0].blockers[0].status).toBe("asking");
    store.setBlockerStatus(pid, bid, "resolved");
    expect(store.projects[0].blockers[0].status).toBe("resolved");
    const texts = store.projects[0].log.map((e) => e.text).join("\n");
    expect(texts).toContain("求助中");
    expect(texts).toContain("已解决");
    // 重复设置同一状态不重复记日志。
    const before = store.projects[0].log.length;
    store.setBlockerStatus(pid, bid, "resolved");
    expect(store.projects[0].log.length).toBe(before);
  });

  it("演算草稿与下一步随写随存；引用 chip 可加可删", () => {
    const store = useProjectStore();
    const pid = store.createProject("数学建模");
    const bid = store.addBlocker(pid, "拟合误差过大");
    store.updateBlockerWork(pid, bid, "\\hat{y} = ax + b");
    store.updateBlockerNextStep(pid, bid, "换加权最小二乘再试");
    store.addRef(pid, bid, "最小二乘法 · 数学分析");
    const blocker = store.projects[0].blockers[0];
    expect(blocker.work).toBe("\\hat{y} = ax + b");
    expect(blocker.nextStep).toBe("换加权最小二乘再试");
    expect(blocker.refs).toEqual(["最小二乘法 · 数学分析"]);
    store.removeRef(pid, bid, 0);
    expect(store.projects[0].blockers[0].refs).toEqual([]);

    setActivePinia(createPinia());
    const reborn = useProjectStore();
    expect(reborn.projects[0].blockers[0].work).toBe("\\hat{y} = ax + b");
    expect(reborn.projects[0].blockers[0].nextStep).toBe("换加权最小二乘再试");
  });

  it("currentBlocker 取第一个未解决卡点；全解决后为空", () => {
    const store = useProjectStore();
    const pid = store.createProject("机器人");
    const b1 = store.addBlocker(pid, "卡点一");
    const b2 = store.addBlocker(pid, "卡点二");
    expect(store.currentBlocker?.id).toBe(b1);
    store.setBlockerStatus(pid, b1, "resolved");
    expect(store.currentBlocker?.id).toBe(b2);
    store.setBlockerStatus(pid, b2, "resolved");
    expect(store.currentBlocker).toBeNull();
  });

  it("删项目/删卡点生效；坏存储兜底为空不白屏", () => {
    const store = useProjectStore();
    const pid = store.createProject("临时");
    const bid = store.addBlocker(pid, "卡点");
    store.removeBlocker(pid, bid);
    expect(store.projects[0].blockers).toHaveLength(0);
    store.removeProject(pid);
    expect(store.projects).toHaveLength(0);

    localStorage.setItem(STORAGE_KEY, "{这不是 JSON");
    setActivePinia(createPinia());
    const reborn = useProjectStore();
    expect(reborn.projects).toEqual([]);
  });
});

describe("ProjectView：三栏工作台装配（需求6）", () => {
  function makeRouter() {
    return createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: "/", name: "home", component: { template: "<div/>" } },
        { path: "/app/project", name: "project", component: { template: "<div/>" } },
      ],
    });
  }

  async function mountView() {
    const router = makeRouter();
    await router.push("/app/project");
    await router.isReady();
    const wrapper = mount(ProjectView, { global: { plugins: [router] } });
    await flushPromises();
    return { wrapper, router };
  }

  it("无项目：空态＋新建入口；填名创建后进入画布", async () => {
    const { wrapper } = await mountView();
    expect(wrapper.find('[data-test="project-create-empty"]').exists()).toBe(true);
    await wrapper.find('[data-test="project-create-empty"]').trigger("click");
    const form = wrapper.find('[data-test="project-create-form"]');
    expect(form.exists()).toBe(true);
    await wrapper.find('[data-test="project-title-input"]').setValue("电赛电源设计");
    await wrapper.find('[data-test="project-create-submit"]').trigger("click");
    await flushPromises();
    const store = useProjectStore();
    expect(store.projects).toHaveLength(1);
    expect(wrapper.find('[data-test="project-canvas"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("建卡点→琥珀待解决；求助→蓝；解决→绿；日志可见；右栏可折叠", async () => {
    const store = useProjectStore();
    const pid = store.createProject("电赛电源设计");
    store.addBlocker(pid, "输出纹波压不下来", "电赛·电源纹波");
    const { wrapper } = await mountView();

    const card = wrapper.find(".project-card");
    expect(card.exists()).toBe(true);
    expect(card.classes()).toContain("project-card--open");
    expect(card.text()).toContain("电赛·电源纹波");
    expect(card.text()).toContain("待解决");

    await wrapper.find('[data-test="blocker-ask"]').trigger("click");
    expect(wrapper.find(".project-card").classes()).toContain("project-card--asking");
    await wrapper.find('[data-test="blocker-resolve"]').trigger("click");
    expect(wrapper.find(".project-card").classes()).toContain("project-card--resolved");

    const rail = wrapper.find('[data-test="project-rail"]');
    expect(rail.text()).toContain("已解决");
    expect(rail.text()).toContain("AI 教练");
    await wrapper.find('[data-test="project-rail-toggle"]').trigger("click");
    expect(wrapper.find('[data-test="project-rail"]').classes()).toContain("project__rail--closed");
    wrapper.unmount();
  });

  it("演算区 v-model 写回 store；左栏点选卡点高亮", async () => {
    const store = useProjectStore();
    const pid = store.createProject("智能车");
    store.addBlocker(pid, "卡点一");
    const bid2 = store.addBlocker(pid, "卡点二");
    const { wrapper } = await mountView();

    const editors = wrapper.findAll(".stub-step-editor");
    expect(editors.length).toBe(2);
    await editors[1].setValue("v = \\omega r");
    expect(store.projects[0].blockers[1].work).toBe("v = \\omega r");

    const items = wrapper.findAll('[data-test^="project-list-item-"]');
    await items[1].trigger("click");
    expect(items[1].classes()).toContain("project__list-item--active");
    expect(store.activeBlockerId).toBe(bid2);
    wrapper.unmount();
  });

  it("源码契约：表面B画布/callout三态边线/既有断点/动效与触控降级", () => {
    const view = src("../views/ProjectView.vue");
    // 表面 B：米色点纸，画布点阵用 30px 档令牌。
    expect(view).toContain("--c-paper-bg");
    expect(view).toContain("--c-paper-dot");
    expect(view).toContain("--paper-dot-gap-canvas");
    // 项目强调色与右栏宽度令牌。
    expect(view).toContain("--c-project");
    expect(view).toContain("--w-project-rail");
    // 卡点三态复用 callout 边线语法（琥珀/蓝/绿），不造第六语义色。
    expect(view).toContain("--co-notice-edge");
    expect(view).toContain("--co-hint-edge");
    expect(view).toContain("--co-answer-edge");
    // 断点只用既有 900/640，不引入第四档。
    expect(view).toContain("max-width: 900px");
    expect(view).toContain("max-width: 640px");
    expect(view).not.toContain("max-width: 1180px");
    expect(view).not.toMatch(/max-width:\s*(768|1024|480)px/);
    // 面板动效规范 340/200ms + reduced-motion 全关。
    expect(view).toContain("340ms");
    expect(view).toContain("200ms");
    expect(view).toContain("prefers-reduced-motion");
    // 触控 ≥44px；外壳锁定＋页面自滚动＋底部安全区。
    expect(view).toContain("pointer: coarse");
    expect(view).toContain("min-height: 44px");
    expect(view).toContain("overscroll-behavior: contain");
    expect(view).toContain("env(safe-area-inset-bottom");
    // 无 CDN、无自由白板渲染器。
    expect(view).not.toContain("cdn.");
    expect(view).not.toContain("https://");
  });

  it("路由契约：/app/project 已登记为 project 路由", () => {
    const routerSrc = src("../router/index.ts");
    expect(routerSrc).toContain('path: "/app/project"');
    expect(routerSrc).toContain('name: "project"');
    // v3.4.0：入口换成带试用锁的外壳，由它渲染 ProjectView。
    expect(routerSrc).toContain("ProjectWorkbenchView.vue");
  });
});
