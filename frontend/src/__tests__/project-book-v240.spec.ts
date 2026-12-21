// @vitest-environment jsdom
import { mount, flushPromises } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { nextTick } from "vue";
import { createMemoryHistory, createRouter } from "vue-router";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import ProjectView from "@/views/ProjectView.vue";
import { useProjectStore } from "@/stores/project";

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: "/", name: "home", component: { template: "<div/>" } },
      { path: "/app/project/workbench", name: "project-workbench", component: { template: "<div/>" } },
    ],
  });
}

async function mountWorkbench() {
  const pinia = createPinia();
  setActivePinia(pinia);
  const router = makeRouter();
  await router.push("/app/project/workbench");
  await router.isReady();
  const wrapper = mount(ProjectView, {
    attachTo: document.body,
    global: { plugins: [pinia, router] },
  });
  await flushPromises();
  return { wrapper, router };
}

function fromBody<T extends Element = HTMLElement>(selector: string): T | null {
  return document.body.querySelector<T>(selector);
}

describe("我的项目本管理弹窗（v2.4.0）", () => {
  beforeEach(() => {
    localStorage.clear();
    document.body.innerHTML = "";
  });

  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("单项目也保留管理入口，点击项目本按钮打开圆角矩形弹窗", async () => {
    const { wrapper } = await mountWorkbench();
    const store = useProjectStore();
    store.createProject("智能车");
    await nextTick();
    const trigger = wrapper.find('[data-test="project-switch"]');
    expect(trigger.exists()).toBe(true);
    expect(trigger.text()).toContain("智能车");
    expect(trigger.text()).toContain("我的项目本 · 1");
    expect(trigger.attributes("aria-haspopup")).toBe("dialog");

    await trigger.trigger("click");
    await nextTick();
    const dialog = fromBody('[data-test="project-book-dialog"]');
    expect(dialog).not.toBeNull();
    expect(dialog?.querySelector('[role="dialog"]')?.getAttribute("aria-modal")).toBe("true");
    expect(dialog?.textContent).toContain("管理项目本");
    expect(dialog?.textContent).toContain("智能车");
    wrapper.unmount();
  });

  it("删除二次确认、取消不删、确认后删除非当前项且保持当前项目", async () => {
    const { wrapper } = await mountWorkbench();
    const store = useProjectStore();
    const first = store.createProject("电赛电源设计");
    const second = store.createProject("智能车");
    store.selectProject(second);
    await nextTick();
    await wrapper.find('[data-test="project-switch"]').trigger("click");
    await nextTick();
    const remove = fromBody<HTMLButtonElement>(`[data-test="project-book-delete-${first}"]`);
    expect(remove).not.toBeNull();
    remove!.click();
    await nextTick();
    expect(store.projects).toHaveLength(2);
    expect(fromBody('[data-test="project-book-dialog"]')?.textContent).toContain("无法恢复");
    fromBody<HTMLButtonElement>('[data-test="project-book-delete-cancel"]')!.click();
    await nextTick();
    expect(store.projects).toHaveLength(2);

    fromBody<HTMLButtonElement>(`[data-test="project-book-delete-${first}"]`)!.click();
    await nextTick();
    fromBody<HTMLButtonElement>('[data-test="project-book-delete-confirm"]')!.click();
    await flushPromises();
    expect(store.projects.map((item) => item.id)).toEqual([second]);
    expect(store.activeProjectId).toBe(second);
    wrapper.unmount();
  });

  it("删除当前项目自动切到剩余项；删除最后一项关闭弹窗回到空态", async () => {
    const { wrapper } = await mountWorkbench();
    const store = useProjectStore();
    const first = store.createProject("项目一");
    const second = store.createProject("项目二");
    await nextTick();
    expect(store.activeProjectId).toBe(second);
    await wrapper.find('[data-test="project-switch"]').trigger("click");
    await nextTick();
    fromBody<HTMLButtonElement>(`[data-test="project-book-delete-${second}"]`)!.click();
    await nextTick();
    fromBody<HTMLButtonElement>('[data-test="project-book-delete-confirm"]')!.click();
    await flushPromises();
    expect(store.activeProjectId).toBe(first);
    expect(fromBody('[data-test="project-book-dialog"]')).not.toBeNull();

    fromBody<HTMLButtonElement>(`[data-test="project-book-delete-${first}"]`)!.click();
    await nextTick();
    fromBody<HTMLButtonElement>('[data-test="project-book-delete-confirm"]')!.click();
    await flushPromises();
    expect(store.projects).toHaveLength(0);
    expect(fromBody('[data-test="project-book-dialog"]')).toBeNull();
    expect(wrapper.find('[data-test="project-create-empty"]').exists()).toBe(true);
    wrapper.unmount();
  });

  it("选择其他项目后弹窗关闭并切换当前项目；Esc 也可取消待确认而不删除", async () => {
    const { wrapper } = await mountWorkbench();
    const store = useProjectStore();
    const first = store.createProject("项目一");
    const second = store.createProject("项目二");
    await nextTick();
    await wrapper.find('[data-test="project-switch"]').trigger("click");
    await nextTick();
    fromBody<HTMLButtonElement>(`[data-test="project-book-open-${first}"]`)!.click();
    await flushPromises();
    expect(store.activeProjectId).toBe(first);
    expect(fromBody('[data-test="project-book-dialog"]')).toBeNull();

    await wrapper.find('[data-test="project-switch"]').trigger("click");
    await nextTick();
    fromBody<HTMLButtonElement>(`[data-test="project-book-delete-${second}"]`)!.click();
    await nextTick();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await nextTick();
    expect(store.projects).toHaveLength(2);
    expect(fromBody('[data-test="project-book-dialog"]')).not.toBeNull();
    document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    await nextTick();
    expect(fromBody('[data-test="project-book-dialog"]')).toBeNull();
    wrapper.unmount();
  });
});
