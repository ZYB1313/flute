/** v3.4.0：试用账号进项目本看到锁页，激活账号照常进入。 */
import { mount } from "@vue/test-utils";
import { createPinia, setActivePinia } from "pinia";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/components/common/CodeLookupCard.vue", () => ({
  default: { name: "CodeLookupCard", template: "<div />" },
}));
vi.mock("vue-router", () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock("@/views/ProjectView.vue", () => ({
  default: { template: '<div data-test="workbench" />' },
}));
vi.mock("@/components/auth/PurchaseFlow.vue", () => ({ default: { template: "<div />" } }));

import type { AccessInfo } from "@/api/auth";
import { useAccessStore } from "@/stores/access";
import ProjectWorkbenchView from "@/views/ProjectWorkbenchView.vue";

function render(state: string) {
  useAccessStore().info = { state } as AccessInfo;
  return mount(ProjectWorkbenchView);
}

describe("project book trial lock", () => {
  beforeEach(() => setActivePinia(createPinia()));

  it("locks the workbench for trial accounts", () => {
    const view = render("trial");
    expect(view.find('[data-test="project-locked"]').exists()).toBe(true);
    expect(view.find('[data-test="workbench"]').exists()).toBe(false);
  });

  it("opens it for activated accounts", () => {
    const view = render("activated");
    expect(view.find('[data-test="project-locked"]').exists()).toBe(false);
    expect(view.find('[data-test="workbench"]').exists()).toBe(true);
  });
});
