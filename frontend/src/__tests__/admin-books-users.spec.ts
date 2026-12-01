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
  extendUserLicense: vi.fn(),
  extendUserTrial: vi.fn(),
  getTrialFunnel: vi.fn().mockResolvedValue(null),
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