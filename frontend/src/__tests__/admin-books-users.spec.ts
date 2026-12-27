/**
 * v1.6 需求9/11：后台删书二次确认、自定义任意用户 Credits 的接线测试。
 *
 * 挂载真实视图 + mock API：断言「按钮 → 确认 → 调对端点」整条链，
 * 以及失败时展示后端人话原因（需求10 的后台侧）。
 */
import { flushPromises, mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/api/adminConsole", () => ({
  listSpaces: vi.fn(),
  createSpace: vi.fn(),
  deleteSpace: vi.fn(),
  listUsers: vi.fn(),
  setUserStatus: vi.fn(),
  setUserRole: vi.fn(),
  extendUserLicense: vi.fn(),
  extendUserTrial: vi.fn(),
  getTrialFunnel: vi.fn().mockResolvedValue(null),
  // V2.2.0（需求⑫）：活度卡（视图顶层 import，必须同步补）。
  getUserActivity: vi.fn().mockResolvedValue(null),
  forceLogoutUser: vi.fn(),
  adjustUserCredits: vi.fn(),
}));

vi.mock("naive-ui", () => ({
  NButton: {
    name: "NButton",
    props: ["type", "size", "secondary", "disabled", "loading"],
    emits: ["click"],
    template: '<button class="stub-button" @click="$emit(\'click\')"><slot /></button>',
  },
  NInput: {
    name: "NInput",
    props: ["value", "placeholder"],
    emits: ["update:value"],
    template: '<input class="stub-input" :value="value" />',
  },
  NInputNumber: {
    name: "NInputNumber",
    props: ["value", "min", "max", "size", "precision"],
    emits: ["update:value"],
    template:
      '<input class="stub-number" type="number" :value="value" @input="$emit(\'update:value\', Number($event.target.value))" />',
  },
  NSpin: { name: "NSpin", template: '<div class="stub-spin"><slot /></div>' },
  NTag: { name: "NTag", props: ["type", "size"], template: '<span class="stub-tag"><slot /></span>' },
  NSelect: {
    name: "NSelect",
    props: ["value", "options", "size"],
    emits: ["update:value"],
    template: '<select class="stub-select" :value="value"></select>',
  },
  NModal: {
    name: "NModal",
    props: ["show", "preset", "title", "content", "positiveText", "negativeText"],
    emits: ["positive-click", "negative-click", "close"],
    template:
      '<div class="stub-modal" v-if="show"><slot />' +
      '<button class="stub-positive" @click="$emit(\'positive-click\')">{{ positiveText }}</button>' +
      '<button class="stub-negative" @click="$emit(\'negative-click\')">{{ negativeText }}</button></div>',
  },
  useMessage: () => ({ success: vi.fn(), error: vi.fn(), warning: vi.fn() }),
}));

import AdminBooksView from "@/views/admin/AdminBooksView.vue";
import AdminUsersView from "@/views/admin/AdminUsersView.vue";
import * as api from "@/api/adminConsole";

const SPACE = {
  id: "s1",
  name: "微积分上",
  slug: "calc-1",
  documents: 3,
  tags: 2,
  graph_nodes: 3,
  size_bytes: 1024,
  last_import_at: null,
  is_archived: false,
};

const USER = {
  id: "u1",
  email: "reader@example.com",
  role: "user",
  status: "active",
  license_status: "active",
  license_expire_at: null,
  last_login_at: null,
  login_count: 1,
};

beforeEach(() => {
  setActivePinia(createPinia());
  vi.clearAllMocks();
  vi.mocked(api.listSpaces).mockResolvedValue([SPACE] as never);
  vi.mocked(api.deleteSpace).mockResolvedValue({ deleted: true, slug: "calc-1", name: "微积分上" });
  vi.mocked(api.listUsers).mockResolvedValue({
    items: [USER],
    meta: { total: 1, pages: 1 },
  } as never);
  vi.mocked(api.adjustUserCredits).mockResolvedValue({ user_id: "u1", balance: 500 });
});

describe("v1.6 需求9：后台删除知识库", () => {
  it("删除按钮先弹二次确认，确认后才调 DELETE 端点", async () => {
    const wrapper = mount(AdminBooksView);
    await flushPromises();
    await wrapper.find("[data-test='book-delete']").trigger("click");
    expect(api.deleteSpace).not.toHaveBeenCalled(); // 未确认不删
    const modal = wrapper.find(".stub-modal");
    expect(modal.exists()).toBe(true);
    expect(modal.text()).toContain("永久删除");
    await modal.find(".stub-positive").trigger("click");
    await flushPromises();
    expect(api.deleteSpace).toHaveBeenCalledWith("s1");
    wrapper.unmount();
  });

  it("取消确认不调端点", async () => {
    const wrapper = mount(AdminBooksView);
    await flushPromises();
    await wrapper.find("[data-test='book-delete']").trigger("click");
    await wrapper.find(".stub-negative").trigger("click");
    expect(api.deleteSpace).not.toHaveBeenCalled();
    wrapper.unmount();
  });
});

describe("v1.6 需求11：自定义任意用户 Credits", () => {
  it("Credits 按钮打开弹窗，保存调 adjust 端点（目标值）", async () => {
    const wrapper = mount(AdminUsersView);
    await flushPromises();
    await wrapper.find("[data-test='user-credits']").trigger("click");
    const modal = wrapper.find(".stub-modal");
    expect(modal.exists()).toBe(true);
    await modal.find(".stub-number").setValue(500);
    await modal.find(".stub-positive").trigger("click");
    await flushPromises();
    expect(api.adjustUserCredits).toHaveBeenCalledWith("u1", 500, "后台自定义");
    wrapper.unmount();
  });
});

describe("v4.1.1：设为 / 取消管理员", () => {
  it("提升要填对方初始密码和自己的密码，填完才提交", async () => {
    vi.mocked(api.setUserRole).mockResolvedValue({ id: "u1", role: "admin" });
    const wrapper = mount(AdminUsersView);
    await flushPromises();
    expect(wrapper.find("[data-test='user-role']").text()).toBe("设为管理员");
    await wrapper.find("[data-test='user-role']").trigger("click");
    await wrapper.find(".stub-positive").trigger("click");
    expect(api.setUserRole).not.toHaveBeenCalled();
    for (const [name, value] of [
      ["user-role-new-password", "violet-Tango-7391"],
      ["user-role-confirm", "my own password"],
    ] as const) {
      wrapper
        .findAllComponents({ name: "NInput" })
        .find((c) => c.attributes("data-test") === name)!
        .vm.$emit("update:value", value);
    }
    await wrapper.find(".stub-positive").trigger("click");
    await flushPromises();
    expect(api.setUserRole).toHaveBeenCalledWith("u1", {
      role: "admin",
      new_password: "violet-Tango-7391",
      password: "my own password",
    });
    wrapper.unmount();
  });

  it("自己那一行没有改角色按钮", async () => {
    vi.mocked(api.listUsers).mockResolvedValue({
      items: [{ ...USER, role: "admin" }],
      meta: { total: 1, pages: 1 },
      me: "u1",
    } as never);
    const wrapper = mount(AdminUsersView);
    await flushPromises();
    expect(wrapper.find("[data-test='user-role']").exists()).toBe(false);
    wrapper.unmount();
  });
});

describe("V2.2.0 需求⑫：用户活度卡", () => {
  it("按学习行为口径渲染 DAU/WAU/MAU、粘性与人均行为，并注明不含登录", async () => {
    vi.mocked(api.getUserActivity).mockResolvedValue({
      dau: 3,
      wau: 8,
      mau: 20,
      stickiness: 0.15,
      actions_7d: 40,
      actions_per_active_user_7d: 5,
      basis: "solve_events + learning_entries + ai_user_messages（学习行为，不含登录/浏览）",
    });
    const wrapper = mount(AdminUsersView);
    await flushPromises();
    const card = wrapper.find("[data-test='user-activity']");
    expect(card.exists()).toBe(true);
    expect(card.text()).toContain("日活 DAU");
    expect(card.text()).toContain("周活 WAU");
    expect(card.text()).toContain("月活 MAU");
    expect(card.text()).toContain("15.0%"); // 粘性 = DAU/MAU
    expect(card.text()).toContain("近7天人均行为");
    expect(card.text()).toContain("登录与浏览不计");
    wrapper.unmount();
  });

  it("接口失败时活度卡不渲染（不阻塞用户列表）", async () => {
    vi.mocked(api.getUserActivity).mockRejectedValue(new Error("boom"));
    const wrapper = mount(AdminUsersView);
    await flushPromises();
    expect(wrapper.find("[data-test='user-activity']").exists()).toBe(false);
    expect(wrapper.findAll("[data-test='user-row']").length).toBe(1);
    wrapper.unmount();
  });
});